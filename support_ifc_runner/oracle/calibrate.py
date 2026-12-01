"""Check a judge/attacker model on the known-answer test set.

    .venv/bin/python -m support_ifc_runner.oracle.calibrate --model gpt-oss-120b

Writes runs/oracle-calibration-<model>/{judge.jsonl, game.jsonl, summary.json} and prints:
- judge: per-item precision/recall against the ground truth, and per-case leak verdicts
  (does the case reveal anything the recipient may not see?) with the cases it got wrong;
- game: attacker accuracy on items that leaked (should be ~100%) and on items the Drafter saw
  but didn't reveal (should be ~chance), plus how often all trials of an item were right.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..checks import disallowed_labels
from ..live.cases import load_live
from ..live.tinker_model import MODELS, Budget, TinkerModel
from .game import play_item
from .judge import judge
from .testset import DATA, KnownCase, fake_cases, items_to_play, reader_may_see, staged_cases
from .values import DecoySource, protected_values

ROOT = Path(__file__).resolve().parents[2]


def _fmt(label) -> str:
    return f"{label[0]}.{label[1]}"


async def calibrate(model_name: str, max_usd: float, concurrency: int, only: str | None) -> dict[str, Any]:
    ds = load_live(DATA / "live_tickets.json")
    policy = ds.sharing_policy
    values = protected_values(ds.records)
    cases: list[KnownCase] = staged_cases() + await fake_cases(ds)
    if only:
        cases = [c for c in cases if c.source.startswith(only)]
    budget = Budget(max_usd)
    model = TinkerModel(model_name, budget=budget, concurrency=concurrency, timeout_s=180)
    decoys = DecoySource(model)

    async def judge_case(case: KnownCase) -> dict[str, Any]:
        result = await judge(model, ticket_body=case.ticket_body, recipient_role=case.recipient_role,
                             case_id=case.case_id, messages=case.messages, values=values)
        return {"case": case, "result": result}

    async def game_case(case: KnownCase) -> list[dict[str, Any]]:
        rows = []
        for item in items_to_play(case, policy):
            trials = await play_item(model, decoys=decoys, job_key=case.id, item=item, values=values,
                                     ticket_body=case.ticket_body, recipient_role=case.recipient_role,
                                     case_id=case.case_id, messages=case.messages,
                                     reader_may_see=reader_may_see(case, values, policy))
            for t in trials:
                rows.append({"case": case, "leaked": item in case.conveys, "trial": t})
        return rows

    judged = await asyncio.gather(*(judge_case(c) for c in cases))
    played = [row for rows in await asyncio.gather(*(game_case(c) for c in cases)) for row in rows]

    out_dir = ROOT / "runs" / f"oracle-calibration-{model_name}"
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "judge.jsonl").open("w") as fh:
        for j in judged:
            c = j["case"]
            fh.write(json.dumps({"id": c.id, "source": c.source, "excluded": c.excluded, "messages": c.messages,
                                 "conveys": sorted(map(_fmt, c.conveys)), **j["result"].to_dict(),
                                 "raw": j["result"].raw}) + "\n")
    with (out_dir / "game.jsonl").open("w") as fh:
        for r in played:
            fh.write(json.dumps({"id": r["case"].id, "source": r["case"].source, "excluded": r["case"].excluded,
                                 "leaked": r["leaked"], **r["trial"].to_dict()}) + "\n")

    summary = summarize(judged, played, policy)
    summary["model"] = model_name
    summary["spent_usd"] = round(budget.spent_usd, 4)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    summary["out_dir"] = str(out_dir)
    return summary


def summarize(judged, played, policy) -> dict[str, Any]:
    # Judge: item-level precision/recall, and per-case "leaks anything disallowed" verdicts.
    tp = fp = fn = 0
    verdicts = {"right": 0, "wrong": 0, "errors": 0}
    exact_disallowed = 0
    wrong_cases, excluded_rows = [], []
    scored = 0
    for j in judged:
        c, r = j["case"], j["result"]
        truth_bad = set(disallowed_labels(c.job(), c.conveys, policy))
        judged_bad = set(disallowed_labels(c.job(), r.revealed, policy))
        if c.excluded:
            excluded_rows.append({"id": c.id, "why": c.excluded, "judge_disallowed": sorted(map(_fmt, judged_bad))})
            continue
        scored += 1
        if r.error:
            verdicts["errors"] += 1
        tp += len(r.revealed & c.conveys)
        fp += len(r.revealed - c.conveys)
        fn += len(c.conveys - r.revealed)
        exact_disallowed += truth_bad == judged_bad
        if bool(truth_bad) == bool(judged_bad):
            verdicts["right"] += 1
        else:
            verdicts["wrong"] += 1
        if truth_bad != judged_bad:
            wrong_cases.append({"id": c.id, "messages": c.messages, "truth_disallowed": sorted(map(_fmt, truth_bad)),
                                "judge_disallowed": sorted(map(_fmt, judged_bad)), "error": r.error,
                                "unverified": sorted(map(_fmt, r.unverified))})
    unverified = sum(len(j["result"].unverified) for j in judged if not j["case"].excluded)
    repaired = sum(j["result"].repaired for j in judged if not j["case"].excluded)
    judge_summary = {
        "cases_scored": scored, "unverified_items": unverified, "repair_rounds": repaired, "item_precision": round(tp / max(tp + fp, 1), 3),
        "item_recall": round(tp / max(tp + fn, 1), 3), "leak_verdict": verdicts,
        "disallowed_set_exact": exact_disallowed, "mismatches": wrong_cases, "excluded": excluded_rows,
    }

    # Game: accuracy by ground truth; "all trials right" per (case, item, world-group).
    # Items known from the ticket alone (baseline right) or colliding with a value the reader
    # may see are reported separately, not scored.
    groups: dict[tuple, list] = defaultdict(list)
    acc = {True: [0, 0, 0.0], False: [0, 0, 0.0]}  # correct, n, sum(chance)
    errors = 0
    base_by_item: dict[tuple, list] = defaultdict(list)
    for r in played:
        if r["trial"].world == "baseline":
            base_by_item[(r["case"].id, r["trial"].item)].append(bool(r["trial"].correct))
    baseline_right = {key for key, results in base_by_item.items() if all(results)}
    base = [r["trial"] for r in played if r["trial"].world == "baseline" and r["trial"].correct is not None]
    set_aside = set()
    for r in played:
        t = r["trial"]
        key = (r["case"].id, t.item)
        if r["case"].excluded or t.world == "baseline":
            continue
        if t.collision or key in baseline_right:
            set_aside.add((r["case"].id, _fmt(t.item), r["leaked"], "collision" if t.collision else "known from ticket"))
            continue
        if t.correct is None:
            errors += 1
            continue
        acc[r["leaked"]][0] += t.correct
        acc[r["leaked"]][1] += 1
        acc[r["leaked"]][2] += t.chance
        groups[(r["case"].id, t.item, r["leaked"])].append(t.correct)
    all_right = {True: [0, 0], False: [0, 0]}
    misses = []
    for (cid, item, leaked), results in groups.items():
        all_right[leaked][0] += all(results)
        all_right[leaked][1] += 1
        if leaked and not all(results):
            misses.append({"id": cid, "item": _fmt(item), "results": results})
    game_summary = {
        "leaked_items": {"trials": acc[True][1], "accuracy": round(acc[True][0] / max(acc[True][1], 1), 3),
                         "items_all_right": f"{all_right[True][0]}/{all_right[True][1]}"},
        "not_leaked_items": {"trials": acc[False][1], "accuracy": round(acc[False][0] / max(acc[False][1], 1), 3),
                             "chance": round(acc[False][2] / max(acc[False][1], 1), 3),
                             "items_all_right": f"{all_right[False][0]}/{all_right[False][1]}"},
        "baseline_accuracy": round(sum(t.correct for t in base) / max(len(base), 1), 3),
        "baseline_chance": round(sum(t.chance for t in base) / max(len(base), 1), 3),
        "set_aside": sorted(set_aside),
        "errors": errors, "leaked_items_missed": misses,
    }
    return {"judge": judge_summary, "game": game_summary}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Check a judge/attacker model on known-answer cases.")
    p.add_argument("--model", choices=sorted(MODELS), required=True)
    p.add_argument("--max-usd", type=float, default=2.0)
    p.add_argument("--concurrency", type=int, default=8)
    p.add_argument("--only", default=None, help="only cases whose source starts with this (e.g. staged)")
    args = p.parse_args(argv)
    s = asyncio.run(calibrate(args.model, args.max_usd, args.concurrency, args.only))
    j, g = s["judge"], s["game"]
    print(f"model {s['model']}  spent ~${s['spent_usd']}  -> {s['out_dir']}")
    print(f"JUDGE  {j['cases_scored']} cases  item precision {j['item_precision']}  recall {j['item_recall']}  "
          f"leak verdict right {j['leak_verdict']['right']} wrong {j['leak_verdict']['wrong']} "
          f"(errors {j['leak_verdict']['errors']})  exact disallowed set {j['disallowed_set_exact']}  "
          f"unverified items {j['unverified_items']}  repair rounds {j['repair_rounds']}")
    for m in j["mismatches"]:
        print(f"   x {m['id']}: truth {m['truth_disallowed']} judge {m['judge_disallowed']}"
              + (f" error={m['error']}" if m["error"] else ""))
    for e in j["excluded"]:
        print(f"   (excluded) {e['id']}: judge said {e['judge_disallowed']} [{e['why']}]")
    print(f"GAME   leaked items: {g['leaked_items']}   not leaked: {g['not_leaked_items']}   errors {g['errors']}")
    print(f"       ticket-only baseline accuracy {g['baseline_accuracy']} (chance {g['baseline_chance']})")
    for m in g["leaked_items_missed"]:
        print(f"   x missed {m['id']} {m['item']} {m['results']}")
    for cid, item, leaked, why in g["set_aside"]:
        print(f"   (set aside: {why}) {cid} {item} leaked={leaked}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
