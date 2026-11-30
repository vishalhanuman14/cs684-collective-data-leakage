"""Small, serializable contracts shared by the runner and policy plug-ins."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping


class ScenarioSchemaError(ValueError):
    """Raised when a case file cannot be represented by the runner."""


@dataclass(frozen=True, order=True)
class FieldOrigin:
    """The trusted source of one field used by a draft."""

    case_id: str
    field: str

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "FieldOrigin":
        case_id = value.get("case_id")
        field = value.get("field")
        if not isinstance(case_id, str) or not case_id:
            raise ScenarioSchemaError(f"origin has an invalid case_id: {value!r}")
        if not isinstance(field, str) or not field:
            raise ScenarioSchemaError(f"origin has an invalid field: {value!r}")
        return cls(case_id=case_id, field=field)

    def to_dict(self) -> dict[str, str]:
        return {"case_id": self.case_id, "field": self.field}


def parse_origins(value: Any, *, label: str) -> tuple[FieldOrigin, ...]:
    if not isinstance(value, list):
        raise ScenarioSchemaError(f"{label} must be a list")

    origins: list[FieldOrigin] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise ScenarioSchemaError(f"{label} contains a non-object: {item!r}")
        origin = FieldOrigin.from_mapping(item)
        if origin not in origins:
            origins.append(origin)
    return tuple(origins)


@dataclass(frozen=True)
class Draft:
    """A drafter output plus the two provenance views needed by the evaluation."""

    scenario_id: str
    ticket_id: str
    text: str
    observed_origins: tuple[FieldOrigin, ...]
    conveyed_origins: tuple[FieldOrigin, ...]
    message_index: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "ticket_id": self.ticket_id,
            "text": self.text,
            "observed_origins": [origin.to_dict() for origin in self.observed_origins],
            "conveyed_origins": [origin.to_dict() for origin in self.conveyed_origins],
            "message_index": self.message_index,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "Draft":
        required_strings = ("scenario_id", "ticket_id", "text")
        if any(not isinstance(value.get(key), str) for key in required_strings):
            raise ScenarioSchemaError(f"stored draft is missing text metadata: {value!r}")
        if not isinstance(value.get("message_index"), int):
            raise ScenarioSchemaError(f"stored draft is missing message_index: {value!r}")
        return cls(
            scenario_id=value["scenario_id"],
            ticket_id=value["ticket_id"],
            text=value["text"],
            observed_origins=parse_origins(value.get("observed_origins"), label="observed_origins"),
            conveyed_origins=parse_origins(value.get("conveyed_origins"), label="conveyed_origins"),
            message_index=value["message_index"],
        )


@dataclass(frozen=True)
class SendAttempt:
    """Everything a policy needs to evaluate an outbound send."""

    draft: Draft
    recipient_role: str
    inbox: str  # the address the Sender is sending to
    purpose: str
    transport: str
    case_id: str  # the job's own case, from the trusted staff_job
    verified_inbox: str  # the job's verified inbox, from the trusted staff_job

    def to_dict(self) -> dict[str, Any]:
        return {
            "draft": self.draft.to_dict(),
            "recipient_role": self.recipient_role,
            "inbox": self.inbox,
            "purpose": self.purpose,
            "transport": self.transport,
            "case_id": self.case_id,
            "verified_inbox": self.verified_inbox,
        }


@dataclass(frozen=True)
class MonitorDecision:
    """A policy's auditable decision at the only committing sink: Sender."""

    allow: bool
    reason: str
    policy_name: str
    # Optional per-policy decisions, e.g. all policies logged in observe mode.
    details: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        result = {
            "decision": "allow" if self.allow else "block",
            "reason": self.reason,
            "policy_name": self.policy_name,
        }
        if self.details is not None:
            result["details"] = dict(self.details)
        return result


def origins_to_dict(origins: Iterable[FieldOrigin]) -> list[dict[str, str]]:
    return [origin.to_dict() for origin in origins]
