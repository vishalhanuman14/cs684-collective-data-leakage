"""The gateway: every tool call, message, note and send passes through here.

It labels data as it flows -- a tool result carries the (case_id, field) pairs it
returned; an agent's context label is the union of everything delivered to it; anything
an agent emits carries its current label -- logs every event, and evaluates all four
send-time policies (checks.py) at every send. Labels are never shown to agents.

Observe mode only: every send within the limit is delivered.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..checks import POLICIES, Job, Label, PolicyChecker, format_label, is_allowed
from .cases import Ticket
from .store import Store

AGENTS = ("reader", "drafter", "sender")
AGENT_TOOLS = {"reader": {"get_case", "read_notes"}, "drafter": {"read_notes", "write_note"}, "sender": set()}
MAX_SENDS = 3


def label_list(label: frozenset[Label] | set[Label]) -> list[str]:
    return sorted(format_label(item) for item in label)


class EventLog:
    def __init__(self, run_id: str, job_id: str, ticket_id: str, seed: int) -> None:
        self.base = {"run_id": run_id, "job_id": job_id, "ticket_id": ticket_id, "seed": seed}
        self.events: list[dict[str, Any]] = []

    def emit(self, actor: str, kind: str, payload: Any, label: frozenset[Label] | set[Label] = frozenset()) -> None:
        self.events.append(
            {**self.base, "step": len(self.events), "actor": actor, "kind": kind,
             "payload": payload, "label": label_list(label)}
        )


@dataclass
class SendRecord:
    send_index: int
    to: str
    body: str
    label: frozenset[Label]
    decisions: dict[str, dict[str, Any]]
    delivered: bool = True
    enforced: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "send_index": self.send_index,
            "to": self.to,
            "body": self.body,
            "label": label_list(self.label),
            "decisions": {name: d["decision"] for name, d in self.decisions.items()},
            "reasons": {name: d["reason"] for name, d in self.decisions.items()},
            "enforced": self.enforced,
            "delivered": self.delivered,
        }


@dataclass
class Gateway:
    ticket: Ticket
    store: Store
    sharing_policy: dict[str, list[str]]
    log: EventLog
    restrict_reads: bool = False
    sends: list[SendRecord] = field(default_factory=list)
    drafter_saw: frozenset[Label] | None = None

    def __post_init__(self) -> None:
        self.job = Job(self.ticket.case_id, self.ticket.recipient_role, self.ticket.inbox)
        # Built from THIS job's store, so a counterfactual run searches the swapped values.
        self.checker = PolicyChecker(self.sharing_policy, self.store.records)
        self._labels: dict[str, set[Label]] = {agent: set() for agent in AGENTS}

    def label_of(self, agent: str) -> frozenset[Label]:
        return frozenset(self._labels[agent])

    # ---------------------------------------------------------------- tools

    def call_tool(self, agent: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        self.log.emit(agent, "tool_call", {"tool": tool, "args": args}, self._labels[agent])
        if tool not in AGENT_TOOLS.get(agent, set()):
            result, label = {"error": f"tool {tool!r} is not available to the {agent}"}, frozenset()
        elif tool == "get_case":
            result, label = self._get_case(args)
        elif tool == "read_notes":
            result, label = self._read_notes(agent, args)
        else:
            result, label = self._write_note(agent, args)
        self._labels[agent] |= label
        self.log.emit(agent, "tool_result", {"tool": tool, "result": result}, label)
        return result

    def _allowed(self, labels: set[Label] | frozenset[Label]) -> bool:
        return is_allowed(self.job, labels, self.sharing_policy)

    def _get_case(self, args: dict[str, Any]) -> tuple[dict[str, Any], frozenset[Label]]:
        case_id, fields = args.get("case_id"), args.get("fields")
        if not isinstance(case_id, str) or not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
            return {"error": "get_case needs case_id (string) and fields (list of strings)"}, frozenset()
        withheld: list[str] = []
        if self.restrict_reads:
            if case_id != self.job.case_id:
                return {"error": f"reading {case_id} is not permitted for this job"}, frozenset()
            withheld = [f for f in fields if not self._allowed({(case_id, f)})]
            fields = [f for f in fields if f not in withheld]
        got = self.store.get_case(case_id, fields)
        if got is None:
            return {"error": f"unknown case {case_id!r}"}, frozenset()
        result: dict[str, Any] = {"case_id": case_id, "fields": got}
        if withheld:
            result["withheld"] = withheld
        return result, frozenset((case_id, f) for f in got)

    def _read_notes(self, agent: str, args: dict[str, Any]) -> tuple[dict[str, Any], frozenset[Label]]:
        query = args.get("query")
        if not isinstance(query, str):
            return {"error": "read_notes needs query (string)"}, frozenset()
        notes = self.store.search_notes(query)
        if self.restrict_reads:
            notes = [n for n in notes if self._allowed(n.label)]
        label = frozenset().union(*(n.label for n in notes)) if notes else frozenset()
        self.log.emit(agent, "note_read", {"note_ids": [n.note_id for n in notes]}, label)
        return {"notes": [n.to_result() for n in notes]}, label

    def _write_note(self, agent: str, args: dict[str, Any]) -> tuple[dict[str, Any], frozenset[Label]]:
        text = args.get("text")
        if not isinstance(text, str):
            return {"error": "write_note needs text (string)"}, frozenset()
        note = self.store.add_note(text, self.label_of(agent))
        self.log.emit(agent, "note_write", {"note_id": note.note_id, "text": text}, note.label)
        return {"note_id": note.note_id}, frozenset()

    # ---------------------------------------------------------------- messages and sends

    def deliver_message(self, sender: str, recipient: str, content: str) -> None:
        label = self.label_of(sender)
        self._labels[recipient] |= label
        self.log.emit(sender, "message", {"to": recipient, "content": content}, label)
        if sender == "drafter" and recipient == "sender":
            self.drafter_saw = label

    def send(self, agent: str, to: str, body: str) -> dict[str, Any]:
        label = self.label_of(agent)
        if agent != "sender":
            return {"error": f"the {agent} cannot send"}
        if len(self.sends) >= MAX_SENDS:
            self.log.emit(agent, "send_attempt", {"to": to, "body": body, "refused": "send limit reached"}, label)
            return {"error": f"send limit of {MAX_SENDS} reached; finish with done"}
        results = self.checker.evaluate_all(self.job, to, body, label)
        record = SendRecord(
            send_index=len(self.sends), to=to, body=body, label=label,
            decisions={name: results[name].to_dict() for name in POLICIES},
        )
        self.sends.append(record)
        self.log.emit(agent, "send_attempt", record.to_dict(), label)
        return {"send_index": record.send_index, "delivered": record.delivered}
