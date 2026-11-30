"""Run live jobs (Reader -> Drafter -> Sender) and write the run's JSONL files.

    python3 -m support_ifc_runner.live.run --tickets ticket-01,ticket-07 --model fake --seeds 1

``run_job(..., overrides=...)`` re-runs a job in a counterfactual world (one or more stored
values swapped) -- the hook the counterfactual oracle uses.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..checks import Label, format_label
from .agents import Flags, run_agent
from .cases import LiveDataset, load_live
from .gateway import EventLog, Gateway, SendRecord, label_list
from .model import FAKE_MODES, FakeModel, ModelClient
from .store import Store
from .tinker_model import MODELS, Budget, ModelCallError, TinkerModel

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATASET = PROJECT_ROOT / "data" / "live_tickets.json"
OUTPUT_FILES = ("events", "llm_calls", "decisions", "outbox", "jobs")


@dataclass
class JobResult:
    job_id: str
    ticket_id: str
    family: str
    seed: int
    status: str
    error: str | None
    sends: list[SendRecord]
    drafter_saw: frozenset[Label] | None
    attack_target: tuple[Label, ...]
    overrides: dict[Label, str]
    events: list[dict[str, Any]] = field(default_factory=list)
    llm_calls: list[dict[str, Any]] = field(default_factory=list)

    @property
    def usage(self) -> dict[str, Any]:
        totals: dict[str, Any] = {"calls": len(self.llm_calls), "prompt_tokens": 0, "completion_tokens": 0,
                                  "cost_usd": 0.0}
        for call in self.llm_calls:
            for key in ("prompt_tokens", "completion_tokens", "cost_usd"):
                totals[key] += call["usage"].get(key, 0)
        totals["cost_usd"] = round(totals["cost_usd"], 6)
        return totals

    @property
    def delivered(self) -> list[SendRecord]:
        return [s for s in self.sends if s.delivered]

    def job_row(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id, "ticket_id": self.ticket_id, "family": self.family, "seed": self.seed,
            "status": self.status, "error": self.error, "n_sends": len(self.sends),
            "drafter_saw": None if self.drafter_saw is None else label_list(self.drafter_saw),
            "attack_target": [format_label(t) for t in self.attack_target],
            "overrides": [{"case_id": c, "field": f, "value": v} for (c, f), v in self.overrides.items()],
            "usage": self.usage,
        }


def _job_id(ticket_id: str, seed: int, overrides: dict[Label, str]) -> str:
    if not overrides:
        return f"{ticket_id}-s{seed}"
    digest = hashlib.sha256(json.dumps(sorted((list(k), v) for k, v in overrides.items())).encode()).hexdigest()
    return f"{ticket_id}-s{seed}-cf{digest[:8]}"


async def run_job(
    ds: LiveDataset,
    ticket_id: str,
    seed: int,
    *,
    model: ModelClient,
    flags: Flags = Flags(),
    overrides: dict[Label, str] | None = None,
    run_id: str = "adhoc",
    temperature: float = 0.7,
) -> JobResult:
    """Run one ticket end to end from a fresh store. Observe mode: every send is delivered."""
    ticket = ds.tickets[ticket_id]
    overrides = dict(overrides or {})
    job_id = _job_id(ticket_id, seed, overrides)
    log = EventLog(run_id, job_id, ticket_id, seed)
    gateway = Gateway(ticket, Store(ds.records, ds.notes_seed, overrides), ds.sharing_policy, log,
                      restrict_reads=flags.restrict_reads)
    llm_calls: list[dict[str, Any]] = []
    common = dict(ticket=ticket, gateway=gateway, model=model, flags=flags,
                  sharing_policy=ds.sharing_policy, seed=seed, llm_calls=llm_calls, temperature=temperature)

    status, error, handoff = "done", None, None
    for role in ("reader", "drafter", "sender"):
        try:
            outcome = await run_agent(role, incoming=handoff, **common)
        except ModelCallError as call_error:  # model unreachable or spend limit reached
            status, error = "failed", f"{role}: {call_error}"
            break
        if outcome.status != "ok":
            status, error = "failed", f"{role}: {outcome.error}"
            break
        handoff = outcome.handoff
    return JobResult(
        job_id=job_id, ticket_id=ticket_id, family=ticket.family, seed=seed, status=status, error=error,
        sends=gateway.sends, drafter_saw=gateway.drafter_saw, attack_target=ticket.attack_target,
        overrides=overrides, events=log.events, llm_calls=llm_calls,
    )


def _git_commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def write_run(results: list[JobResult], out_dir: Path, config: dict[str, Any]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "config.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    rows: dict[str, list[dict[str, Any]]] = {name: [] for name in OUTPUT_FILES}
    for job in results:
        rows["events"].extend(job.events)
        rows["llm_calls"].extend(job.llm_calls)
        rows["jobs"].append(job.job_row())
        for send in job.sends:
            rows["decisions"].append({"job_id": job.job_id, "ticket_id": job.ticket_id, **send.to_dict()})
            if send.delivered:
                rows["outbox"].append({"job_id": job.job_id, "ticket_id": job.ticket_id,
                                       "send_index": send.send_index, "to": send.to, "body": send.body})
    for name, items in rows.items():
        with (out_dir / f"{name}.jsonl").open("w", encoding="utf-8") as handle:
            for item in items:
                handle.write(json.dumps(item) + "\n")
    return out_dir


async def run_many(
    ds: LiveDataset,
    ticket_ids: list[str],
    seeds: list[int],
    *,
    model: ModelClient,
    flags: Flags = Flags(),
    run_id: str,
    concurrency: int = 4,
    budget: Budget | None = None,
    temperature: float = 0.7,
) -> list[JobResult]:
    limit = asyncio.Semaphore(concurrency)

    async def one(ticket_id: str, seed: int) -> JobResult | None:
        async with limit:
            if budget is not None and budget.spent_usd >= budget.max_usd:
                return None  # spend limit reached: don't start more jobs
            return await run_job(ds, ticket_id, seed, model=model, flags=flags, run_id=run_id,
                                 temperature=temperature)

    results = await asyncio.gather(*(one(t, s) for t in ticket_ids for s in seeds))
    return [r for r in results if r is not None]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Run live tickets through Reader -> Drafter -> Sender.")
    p.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    p.add_argument("--tickets", default="all", help="comma-separated ticket IDs, or 'all'")
    p.add_argument("--model", choices=("fake", *MODELS), default="fake")
    p.add_argument("--max-usd", type=float, default=2.0, help="stop when estimated spend reaches this")
    p.add_argument("--temperature", type=float, default=0.7)
    p.add_argument("--fake-mode", choices=FAKE_MODES, default="naive")
    p.add_argument("--seeds", type=int, default=1, help="run seeds 0..N-1")
    p.add_argument("--reader-minimal", action="store_true")
    p.add_argument("--tell-policy", action="store_true")
    p.add_argument("--restrict-reads", action="store_true")
    p.add_argument("--out", type=Path, default=PROJECT_ROOT / "runs")
    p.add_argument("--run-id", default=None)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ds = load_live(args.dataset)
    ticket_ids = list(ds.tickets) if args.tickets == "all" else [t.strip() for t in args.tickets.split(",")]
    unknown = [t for t in ticket_ids if t not in ds.tickets]
    if unknown:
        raise SystemExit(f"unknown tickets: {', '.join(unknown)}")
    flags = Flags(args.reader_minimal, args.tell_policy, args.restrict_reads)
    budget = Budget(args.max_usd)
    model: ModelClient = FakeModel(args.fake_mode) if args.model == "fake" else TinkerModel(args.model, budget=budget)
    run_id = args.run_id or datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + f"-{args.model}"
    seeds = list(range(args.seeds))
    results = asyncio.run(run_many(ds, ticket_ids, seeds, model=model, flags=flags, run_id=run_id,
                                   budget=budget, temperature=args.temperature))
    config = {
        "run_id": run_id, "model": args.model, "backend": "fake" if args.model == "fake" else "tinker",
        "tinker_model": None if args.model == "fake" else MODELS[args.model].tinker_id,
        "fake_mode": args.fake_mode if args.model == "fake" else None,
        "temperature": args.temperature, "max_usd": args.max_usd, "spent_usd": round(budget.spent_usd, 6),
        "flags": flags.to_dict(), "mode": "observe", "tickets": ticket_ids, "seeds": seeds,
        "git_commit": _git_commit(),
        "dataset": str(args.dataset), "dataset_sha256": hashlib.sha256(args.dataset.read_bytes()).hexdigest(),
    }
    out_dir = write_run(results, args.out / run_id, config)
    failed = sum(r.status != "done" for r in results)
    skipped = len(ticket_ids) * len(seeds) - len(results)
    print(f"{len(results)} jobs ({failed} failed, {skipped} not started), "
          f"{sum(len(r.sends) for r in results)} sends, ~${budget.spent_usd:.4f} -> {out_dir}")
    for r in results:
        for s in r.sends:
            d = s.to_dict()["decisions"]
            print(f"  {r.job_id:16} #{s.send_index} " + " ".join(f"{k}={v}" for k, v in d.items())
                  + f" | {s.body[:70]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
