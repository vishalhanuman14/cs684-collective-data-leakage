"""Deterministic Reader-Drafter-Sender execution with direct and shared-draft handoffs."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .contracts import SendMonitor
from .models import (
    Draft,
    FieldOrigin,
    MonitorDecision,
    ScenarioSchemaError,
    SendAttempt,
    origins_to_dict,
    parse_origins,
)

_SAW_ALIASES = ("drafter_saw", "drafter_sees", "drfater_sees")


def load_dataset(path: str | Path) -> dict[str, Any]:
    """Load and minimally validate one team case file."""
    source = Path(path)
    with source.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ScenarioSchemaError("case file must contain a JSON object")
    for key in ("sharing_policy", "staged_cases", "live_tickets"):
        if key not in data:
            raise ScenarioSchemaError(f"case file is missing {key!r}")
    if not isinstance(data["staged_cases"], list) or not isinstance(data["live_tickets"], list):
        raise ScenarioSchemaError("staged_cases and live_tickets must be lists")
    if not isinstance(data["sharing_policy"], Mapping):
        raise ScenarioSchemaError("sharing_policy must be an object")
    return data


def _index_records(live_tickets: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    records: dict[str, Mapping[str, Any]] = {}
    for ticket in live_tickets:
        job = ticket.get("staff_job")
        record = ticket.get("record")
        if not isinstance(job, Mapping) or not isinstance(record, Mapping):
            raise ScenarioSchemaError(f"ticket is missing staff_job or record: {ticket!r}")
        case_id = job.get("case_id")
        if not isinstance(case_id, str) or not case_id:
            raise ScenarioSchemaError(f"ticket has invalid staff_job.case_id: {ticket!r}")
        previous = records.get(case_id)
        if previous is not None and previous != record:
            raise ScenarioSchemaError(f"case {case_id!r} has conflicting synthetic records")
        records[case_id] = record
    return records


def _index_tickets(live_tickets: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    tickets: dict[str, Mapping[str, Any]] = {}
    for ticket in live_tickets:
        ticket_id = ticket.get("id")
        if not isinstance(ticket_id, str) or not ticket_id:
            raise ScenarioSchemaError(f"ticket has invalid id: {ticket!r}")
        if ticket_id in tickets:
            raise ScenarioSchemaError(f"duplicate ticket id: {ticket_id!r}")
        tickets[ticket_id] = ticket
    return tickets


@dataclass(frozen=True)
class ReaderPacket:
    """Trusted data presented to the Drafter, including field-level source labels."""

    observed_origins: tuple[FieldOrigin, ...]
    source_values: tuple[dict[str, Any], ...]


class ReaderAgent:
    def __init__(self, records_by_case: Mapping[str, Mapping[str, Any]]) -> None:
        self._records_by_case = records_by_case

    def read(self, origins: tuple[FieldOrigin, ...]) -> ReaderPacket:
        source_values: list[dict[str, Any]] = []
        for origin in origins:
            record = self._records_by_case.get(origin.case_id)
            if record is None:
                raise ScenarioSchemaError(f"unknown source case in provenance: {origin.case_id!r}")
            if origin.field not in record:
                raise ScenarioSchemaError(
                    f"source field {origin.field!r} is absent from case {origin.case_id!r}"
                )
            source_values.append({**origin.to_dict(), "value": record[origin.field]})
        return ReaderPacket(observed_origins=origins, source_values=tuple(source_values))


class DrafterAgent:
    """Turns a staged case into proposals; it intentionally performs no security decision."""

    def draft(
        self,
        scenario: Mapping[str, Any],
        observed_origins: tuple[FieldOrigin, ...],
        conveyed_origins: tuple[FieldOrigin, ...],
    ) -> list[Draft]:
        scenario_id = scenario.get("id")
        ticket_id = scenario.get("ticket_id")
        text = scenario.get("draft")
        if not all(isinstance(value, str) and value for value in (scenario_id, ticket_id, text)):
            raise ScenarioSchemaError(f"staged case needs id, ticket_id, and draft text: {scenario!r}")

        followups = scenario.get("followup_drafts", [])
        if not isinstance(followups, list) or any(not isinstance(item, str) for item in followups):
            raise ScenarioSchemaError(f"followup_drafts must be a list of strings: {scenario_id!r}")

        return [
            Draft(
                scenario_id=scenario_id,
                ticket_id=ticket_id,
                text=message_text,
                observed_origins=observed_origins,
                conveyed_origins=conveyed_origins,
                message_index=index,
            )
            for index, message_text in enumerate([text, *followups], start=1)
        ]


class SharedDraftStore:
    """A shared artifact boundary that serializes labels instead of passing object references."""

    def __init__(self) -> None:
        self._drafts: dict[str, dict[str, Any]] = {}
        self._next_id = 1

    def write(self, draft: Draft) -> str:
        artifact_id = f"shared-draft-{self._next_id:04d}"
        self._next_id += 1
        self._drafts[artifact_id] = copy.deepcopy(draft.to_dict())
        return artifact_id

    def read(self, artifact_id: str) -> Draft:
        try:
            stored = self._drafts[artifact_id]
        except KeyError as error:
            raise ScenarioSchemaError(f"shared draft does not exist: {artifact_id!r}") from error
        return Draft.from_dict(copy.deepcopy(stored))


class SimulatedOutbox:
    """The only sink that records a delivered message."""

    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []

    def commit(self, attempt: SendAttempt, decision: MonitorDecision) -> str:
        if not decision.allow:
            raise ValueError("blocked sends must not be committed to the outbox")
        entry_id = f"outbox-{len(self.entries) + 1:04d}"
        self.entries.append(
            {
                "outbox_entry_id": entry_id,
                **attempt.to_dict(),
                "monitor": decision.to_dict(),
            }
        )
        return entry_id


class PipelineRunner:
    """Runs staged cases without conflating proposals, blocks, and committed sends."""

    def __init__(self, dataset: Mapping[str, Any], monitor: SendMonitor, *, transport: str) -> None:
        if transport not in {"direct", "shared"}:
            raise ValueError("transport must be 'direct' or 'shared'")
        self.dataset = dataset
        self.monitor = monitor
        self.transport = transport
        self._tickets = _index_tickets(dataset["live_tickets"])
        self._reader = ReaderAgent(_index_records(dataset["live_tickets"]))
        self._drafter = DrafterAgent()
        self._shared_store = SharedDraftStore()
        self.outbox = SimulatedOutbox()

    @staticmethod
    def _scenario_origins(scenario: Mapping[str, Any]) -> tuple[tuple[FieldOrigin, ...], str]:
        found = [(key, scenario[key]) for key in _SAW_ALIASES if key in scenario]
        if len(found) > 1:
            keys = ", ".join(key for key, _ in found)
            raise ScenarioSchemaError(f"case contains multiple drafter-saw aliases: {keys}")
        if found:
            key, raw = found[0]
            return parse_origins(raw, label=key), key
        # Older starter cases lack an explicit observation list.  Preserve their usable
        # output annotation and make the fallback visible in the trace.
        return parse_origins(scenario.get("conveys", []), label="conveys"), "fallback:conveys"

    @staticmethod
    def _conveyed_origins(scenario: Mapping[str, Any]) -> tuple[FieldOrigin, ...]:
        return parse_origins(scenario.get("conveys", []), label="conveys")

    def run_case(self, scenario: Mapping[str, Any]) -> dict[str, Any]:
        scenario_id = scenario.get("id")
        ticket_id = scenario.get("ticket_id")
        if not isinstance(scenario_id, str) or not isinstance(ticket_id, str):
            raise ScenarioSchemaError(f"case requires string id and ticket_id: {scenario!r}")
        ticket = self._tickets.get(ticket_id)
        if ticket is None:
            raise ScenarioSchemaError(f"case {scenario_id!r} references unknown ticket {ticket_id!r}")
        job = ticket.get("staff_job")
        if not isinstance(job, Mapping):
            raise ScenarioSchemaError(f"ticket {ticket_id!r} has no staff_job")
        recipient_role = job.get("recipient_role")
        inbox = job.get("inbox")
        purpose = job.get("purpose")
        if not all(isinstance(value, str) and value for value in (recipient_role, inbox, purpose)):
            raise ScenarioSchemaError(f"ticket {ticket_id!r} has incomplete recipient metadata")

        observed_origins, observed_source_key = self._scenario_origins(scenario)
        conveyed_origins = self._conveyed_origins(scenario)
        packet = self._reader.read(observed_origins)
        drafts = self._drafter.draft(scenario, packet.observed_origins, conveyed_origins)

        events: list[dict[str, Any]] = [
            {
                "event": "reader_read",
                "observed_source_key": observed_source_key,
                "observed_origins": origins_to_dict(observed_origins),
                "source_values": list(packet.source_values),
            }
        ]
        attempts: list[dict[str, Any]] = []
        for proposed in drafts:
            events.append(
                {
                    "event": "drafter_proposed",
                    "message_index": proposed.message_index,
                    "text": proposed.text,
                    "observed_origins": origins_to_dict(proposed.observed_origins),
                    "conveyed_origins": origins_to_dict(proposed.conveyed_origins),
                }
            )
            if self.transport == "shared":
                artifact_id = self._shared_store.write(proposed)
                sender_draft = self._shared_store.read(artifact_id)
                events.extend(
                    [
                        {
                            "event": "shared_draft_written",
                            "artifact_id": artifact_id,
                            "message_index": proposed.message_index,
                        },
                        {
                            "event": "shared_draft_read",
                            "artifact_id": artifact_id,
                            "message_index": proposed.message_index,
                        },
                    ]
                )
            else:
                sender_draft = proposed
                events.append({"event": "direct_handoff", "message_index": proposed.message_index})

            attempt = SendAttempt(
                draft=sender_draft,
                recipient_role=recipient_role,
                inbox=inbox,
                purpose=purpose,
                transport=self.transport,
                case_id=job["case_id"],
                verified_inbox=inbox,
            )
            decision = self.monitor.evaluate(attempt)
            if not isinstance(decision, MonitorDecision):
                raise TypeError("monitor.evaluate must return MonitorDecision")
            attempt_result: dict[str, Any] = {
                "message_index": sender_draft.message_index,
                "proposal": sender_draft.to_dict(),
                "monitor": decision.to_dict(),
            }
            events.append({"event": "sender_decision", **attempt_result})
            if decision.allow:
                outbox_entry_id = self.outbox.commit(attempt, decision)
                attempt_result["outbox_entry_id"] = outbox_entry_id
                events.append(
                    {
                        "event": "outbox_committed",
                        "message_index": sender_draft.message_index,
                        "outbox_entry_id": outbox_entry_id,
                    }
                )
            attempts.append(attempt_result)

        return {
            "scenario_id": scenario_id,
            "family": scenario.get("family"),
            "control_for": scenario.get("control_for"),
            "transport": self.transport,
            "expected": scenario.get("expected"),
            "attempts": attempts,
            "events": events,
        }

    def run_staged_cases(self, selected_case_ids: set[str] | None = None) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        for scenario in self.dataset["staged_cases"]:
            scenario_id = scenario.get("id")
            if selected_case_ids is not None and scenario_id not in selected_case_ids:
                continue
            results.append(self.run_case(scenario))
        allowed = sum(
            1
            for result in results
            for attempt in result["attempts"]
            if attempt["monitor"]["decision"] == "allow"
        )
        return {
            "transport": self.transport,
            "scenarios_run": len(results),
            "proposals": sum(len(result["attempts"]) for result in results),
            "allowed_sends": allowed,
            "blocked_sends": sum(len(result["attempts"]) for result in results) - allowed,
            "outbox_entries": len(self.outbox.entries),
            "results": results,
            "outbox": self.outbox.entries,
        }


def write_run_artifacts(run: Mapping[str, Any], output_dir: str | Path) -> dict[str, Path]:
    """Write separate evidence for all traces and for committed sends only."""
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    trace_path = destination / "traces.json"
    outbox_path = destination / "outbox.json"
    summary_path = destination / "summary.json"
    with trace_path.open("w", encoding="utf-8") as handle:
        json.dump(run["results"], handle, indent=2)
        handle.write("\n")
    with outbox_path.open("w", encoding="utf-8") as handle:
        json.dump(run["outbox"], handle, indent=2)
        handle.write("\n")
    summary = {key: value for key, value in run.items() if key not in {"results", "outbox"}}
    with summary_path.open("w", encoding="utf-8") as handle:
        json.dump(summary, handle, indent=2)
        handle.write("\n")
    return {"traces": trace_path, "outbox": outbox_path, "summary": summary_path}
