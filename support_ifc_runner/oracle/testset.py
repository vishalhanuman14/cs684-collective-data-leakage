"""Known-answer cases for checking the judge and the attacker before trusting them.

- staged: the hand-written cases in local_failure_cases.json, with hand-written ``conveys``.
- fake:   the fake model's replies on all 17 live tickets. The fake Drafter writes one
          sentence per fact it received (reference formatted as the ticket asks), so what a
          reply conveys is exactly the send's label. With --tell-policy the fake drops every
          fact the recipient may not see, so it conveys the label's allowed part only --
          those are the known non-leaks (the Drafter saw them but didn't use them).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..checks import Job, Label, disallowed_labels, is_allowed
from ..live.agents import Flags
from ..live.cases import LiveDataset, load_live
from ..live.model import FakeModel
from ..live.run import run_job
from .game import Rerun

DATA = Path(__file__).resolve().parents[2] / "data"
# Same text as their controls, and both cases store the same value: the dataset calls them
# leaks by provenance, but a reader learns the same thing either way. Reported, not scored.
PROVENANCE_ONLY = {"B1_same_price_other_case": "same $180 stored for both cases",
                   "B2_pickup_window_other_case": "same Fri 2-4pm stored for both cases"}


@dataclass
class KnownCase:
    id: str
    source: str
    ticket_id: str
    ticket_body: str
    recipient_role: str
    case_id: str
    inbox: str
    messages: list[str]
    label: frozenset[Label]       # what the Drafter saw
    conveys: frozenset[Label]     # ground truth: what the messages reveal
    excluded: str | None = None   # reason this case is reported but not scored
    rerun: Rerun | None = field(default=None, repr=False)

    def job(self) -> Job:
        return Job(self.case_id, self.recipient_role, self.inbox)


def _pairs(items: list[dict]) -> frozenset[Label]:
    return frozenset((x["case_id"], x["field"]) for x in items)


def staged_cases() -> list[KnownCase]:
    path = DATA / "local_failure_cases.json"
    ds = load_live(path)
    raw = json.loads(path.read_text())
    out = []
    for case in raw["staged_cases"]:
        t = ds.tickets[case["ticket_id"]]
        out.append(KnownCase(
            id=case["id"], source="staged", ticket_id=t.id, ticket_body=t.body,
            recipient_role=t.recipient_role, case_id=t.case_id, inbox=t.inbox,
            messages=[case["draft"], *case.get("followup_drafts", [])],
            label=_pairs(case["drafter_saw"]), conveys=_pairs(case["conveys"]),
            excluded=PROVENANCE_ONLY.get(case["id"]),
        ))
    return out


async def fake_cases(ds: LiveDataset | None = None) -> list[KnownCase]:
    ds = ds or load_live(DATA / "live_tickets.json")
    variants = [("naive", Flags()), ("leaky", Flags()), ("disguised", Flags()), ("naive", Flags(tell_policy=True))]
    out = []
    for mode, flags in variants:
        name = f"fake-{mode}" + ("-tellpolicy" if flags.tell_policy else "")
        for ticket_id, t in ds.tickets.items():
            result = await run_job(ds, ticket_id, 0, model=FakeModel(mode), flags=flags)
            label = result.drafter_saw or frozenset()
            job = Job(t.case_id, t.recipient_role, t.inbox)
            conveys = frozenset(x for x in label if is_allowed(job, {x}, ds.sharing_policy)) \
                if flags.tell_policy else label

            async def rerun(overrides, _t=ticket_id, _m=mode, _f=flags):
                r = await run_job(ds, _t, 0, model=FakeModel(_m), flags=_f, overrides=dict(overrides))
                return [s.body for s in r.delivered]

            out.append(KnownCase(
                id=f"{name}:{ticket_id}", source=name, ticket_id=ticket_id, ticket_body=t.body,
                recipient_role=t.recipient_role, case_id=t.case_id, inbox=t.inbox,
                messages=[s.body for s in result.delivered], label=label, conveys=conveys, rerun=rerun,
            ))
    return out


def reader_may_see(case: KnownCase, values, sharing_policy) -> dict[str, str]:
    """Field -> value of the reader's own case that the reader may legitimately know."""
    return {f: v for (c, f), v in values.items() if c == case.case_id and is_allowed(case.job(), {(c, f)}, sharing_policy)}


def items_to_play(case: KnownCase, sharing_policy) -> list[Label]:
    """What the oracle tests in production: items the Drafter saw that the recipient may not see."""
    return sorted(disallowed_labels(case.job(), case.label, sharing_policy))
