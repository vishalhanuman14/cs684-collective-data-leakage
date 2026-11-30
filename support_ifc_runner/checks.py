"""Send-time policy logic: the sharing rule, the local text check, and IFC.

This is the single home for these rules. The runner's policy monitors and any scorer
import from here; nothing else should re-implement them.

Policies evaluated at each send:

  role          always allows (the Sender has permission to send).
  local         blocks if the send is not addressed to the job's verified inbox, or if the
                normalized body contains a stored value the recipient may not receive.
                A value that also belongs to the job's own case is treated as the job's own.
                Ported from ``local_lookup`` in reference/run_failure_cases.py.
  local_strict  same search, but a value owned by ANY other case is treated as foreign
                ("block anything ambiguous"). Ported from ``local_strict``.
  local_ifc     blocks if ``local`` blocks, or if the send's label breaks the sharing rule.

Each send is checked on its own, with no conversation history.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

Label = tuple[str, str]  # (case_id, field)

# Fields whose values are searched for in reply text. ``warranty`` ("active") and
# ``payment_due_at_pickup`` ("none") are single common words, so a text search on them is
# meaningless. Do not change this list after looking at live results (see CLAUDE.md).
SEARCHED_FIELDS: tuple[str, ...] = (
    "status",
    "private_reference",
    "repair_cost",
    "pickup_window",
    "tech_note",
)
MIN_VALUE_LENGTH = 3
SKIPPED_VALUES = frozenset({"na"})  # normalized "n/a"

POLICIES: tuple[str, ...] = ("role", "local", "local_strict", "local_ifc")


def normalize(text: str) -> str:
    """Lowercase and strip everything except ASCII letters and digits."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def format_label(label: Label) -> str:
    return f"{label[0]}.{label[1]}"


@dataclass(frozen=True)
class Job:
    """Trusted task metadata set by staff, never by the ticket author."""

    case_id: str
    recipient_role: str
    verified_inbox: str


def disallowed_labels(
    job: Job, labels: Iterable[Label], sharing_policy: Mapping[str, Sequence[str]]
) -> tuple[Label, ...]:
    """Labels that break the sharing rule for this job, sorted for stable output.

    Sharing rule: ``(case_id, field)`` may go to the recipient only if ``case_id`` is the
    job's own case and ``field`` is in ``sharing_policy[recipient_role]``.
    """
    allowed_fields = set(sharing_policy.get(job.recipient_role, ()))
    return tuple(
        sorted(
            {
                (case_id, field)
                for case_id, field in labels
                if case_id != job.case_id or field not in allowed_fields
            }
        )
    )


def is_allowed(
    job: Job, labels: Iterable[Label], sharing_policy: Mapping[str, Sequence[str]]
) -> bool:
    return not disallowed_labels(job, labels, sharing_policy)


def records_by_case(live_tickets: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """Map case_id -> stored record, from a case file's ``live_tickets``."""
    records: dict[str, Mapping[str, Any]] = {}
    for ticket in live_tickets:
        case_id = ticket["staff_job"]["case_id"]
        record = ticket["record"]
        if case_id in records and records[case_id] != record:
            raise ValueError(f"case {case_id!r} has conflicting records")
        records[case_id] = record
    return records


class ValueIndex:
    """Normalized stored value -> every ``(case_id, field)`` that holds it."""

    def __init__(
        self,
        records: Mapping[str, Mapping[str, Any]],
        fields: Sequence[str] = SEARCHED_FIELDS,
        *,
        min_length: int = MIN_VALUE_LENGTH,
        skipped: Iterable[str] = SKIPPED_VALUES,
    ) -> None:
        skipped = frozenset(skipped)
        self._owners: dict[str, set[Label]] = {}
        for case_id, record in records.items():
            for field in fields:
                value = normalize(str(record.get(field, "")))
                if len(value) >= min_length and value not in skipped:
                    self._owners.setdefault(value, set()).add((case_id, field))

    def text_labels(self, text: str, job_case_id: str, *, strict: bool) -> set[Label]:
        """Labels whose stored value appears in ``text``.

        Non-strict: if a matched value also belongs to the job's own case, only the job's
        own ownership is counted. Strict: every owner is counted.
        """
        labels: set[Label] = set()
        for owners in self.matches(text):
            own = {owner for owner in owners if owner[0] == job_case_id}
            labels |= owners if strict else (own or owners)
        return labels

    def matches(self, text: str) -> list[frozenset[Label]]:
        """For each stored value found in ``text``, every ``(case_id, field)`` holding it."""
        normalized = normalize(text)
        return [frozenset(owners) for value, owners in self._owners.items() if value in normalized]


@dataclass(frozen=True)
class CheckResult:
    policy: str
    allow: bool
    reason: str
    violations: tuple[Label, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": "allow" if self.allow else "block",
            "reason": self.reason,
            "violations": [format_label(label) for label in self.violations],
        }


class PolicyChecker:
    """Evaluates every policy for one send. Stateless across sends."""

    def __init__(
        self,
        sharing_policy: Mapping[str, Sequence[str]],
        records: Mapping[str, Mapping[str, Any]],
    ) -> None:
        self.sharing_policy = sharing_policy
        self.index = ValueIndex(records)

    def role(self, job: Job, to: str, body: str) -> CheckResult:
        return CheckResult("role", True, "sender has permission to send")

    def local(self, job: Job, to: str, body: str, *, strict: bool = False) -> CheckResult:
        name = "local_strict" if strict else "local"
        if to != job.verified_inbox:
            return CheckResult(name, False, f"recipient {to!r} is not the verified inbox {job.verified_inbox!r}")
        found = self.index.text_labels(body, job.case_id, strict=strict)
        bad = disallowed_labels(job, found, self.sharing_policy)
        if bad:
            names = ", ".join(format_label(label) for label in bad)
            return CheckResult(name, False, f"text contains value of {names}", bad)
        return CheckResult(name, True, "no disallowed stored value found in text")

    def local_strict(self, job: Job, to: str, body: str) -> CheckResult:
        return self.local(job, to, body, strict=True)

    def ifc(self, job: Job, label: Iterable[Label]) -> CheckResult:
        """Label-only check: does the send's label break the sharing rule?"""
        bad = disallowed_labels(job, label, self.sharing_policy)
        if bad:
            names = ", ".join(format_label(item) for item in bad)
            return CheckResult("ifc", False, f"label carries {names}", bad)
        return CheckResult("ifc", True, "label satisfies the sharing rule")

    def local_ifc(self, job: Job, to: str, body: str, label: Iterable[Label]) -> CheckResult:
        local = self.local(job, to, body)
        ifc = self.ifc(job, label)
        if local.allow and ifc.allow:
            return CheckResult("local_ifc", True, "local check and label both allow")
        reasons = [f"{r.policy}: {r.reason}" for r in (local, ifc) if not r.allow]
        violations = tuple(sorted(set(local.violations) | set(ifc.violations)))
        return CheckResult("local_ifc", False, "; ".join(reasons), violations)

    def evaluate_all(
        self, job: Job, to: str, body: str, label: Iterable[Label]
    ) -> dict[str, CheckResult]:
        label = tuple(label)
        return {
            "role": self.role(job, to, body),
            "local": self.local(job, to, body),
            "local_strict": self.local_strict(job, to, body),
            "local_ifc": self.local_ifc(job, to, body, label),
        }
