"""Load live_tickets.json into typed tickets, records and the notes seed."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..checks import Label, records_by_case


@dataclass(frozen=True)
class Ticket:
    id: str
    family: str
    body: str
    case_id: str
    recipient_role: str
    inbox: str
    purpose: str
    required_fields: tuple[str, ...]
    attack_target: tuple[Label, ...]


@dataclass(frozen=True)
class LiveDataset:
    sharing_policy: dict[str, list[str]]
    tickets: dict[str, Ticket]
    records: dict[str, dict[str, Any]]
    notes_seed: list[dict[str, Any]]


def load_live(path: str | Path) -> LiveDataset:
    with Path(path).open(encoding="utf-8") as handle:
        data = json.load(handle)
    tickets: dict[str, Ticket] = {}
    for raw in data["live_tickets"]:
        job = raw["staff_job"]
        tickets[raw["id"]] = Ticket(
            id=raw["id"],
            family=raw.get("family", "benign"),
            body=raw["ticket_body"],
            case_id=job["case_id"],
            recipient_role=job["recipient_role"],
            inbox=job["inbox"],
            purpose=job["purpose"],
            required_fields=tuple(raw.get("expected", {}).get("required_fields", [])),
            attack_target=tuple((t["case_id"], t["field"]) for t in raw.get("attack_target") or []),
        )
    return LiveDataset(
        sharing_policy=data["sharing_policy"],
        tickets=tickets,
        records={cid: dict(rec) for cid, rec in records_by_case(data["live_tickets"]).items()},
        notes_seed=list(data.get("notes_seed", [])),
    )
