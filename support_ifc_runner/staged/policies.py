"""Runner monitors for the experimental send-time policies (logic lives in checks.py).

Observe mode (the main runs): every send is delivered, and the decisions of all policies
are logged in ``MonitorDecision.details`` so they can be scored on identical outputs.

Enforce mode: one named policy decides delivery; the others are still logged.

Use with the CLI, for example:

    --monitor support_ifc_runner.staged.policies:create_observe
    --monitor support_ifc_runner.staged.policies:create_enforce_local_ifc
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..checks import POLICIES, Job, PolicyChecker, records_by_case
from .models import MonitorDecision, SendAttempt


class PolicyMonitor:
    def __init__(self, checker: PolicyChecker, enforce: str | None = None) -> None:
        if enforce is not None and enforce not in POLICIES:
            raise ValueError(f"unknown policy {enforce!r}; choose from {POLICIES}")
        self.checker = checker
        self.enforce = enforce

    def evaluate(self, attempt: SendAttempt) -> MonitorDecision:
        job = Job(
            case_id=attempt.case_id,
            recipient_role=attempt.recipient_role,
            verified_inbox=attempt.verified_inbox,
        )
        # The IFC label of this send is what the Drafter was exposed to.
        label = [(origin.case_id, origin.field) for origin in attempt.draft.observed_origins]
        results = self.checker.evaluate_all(job, attempt.inbox, attempt.draft.text, label)
        details = {name: result.to_dict() for name, result in results.items()}
        summary = ", ".join(f"{name}={details[name]['decision']}" for name in POLICIES)

        if self.enforce is None:
            return MonitorDecision(True, f"observe mode; {summary}", "observe", details)
        enforced = results[self.enforce]
        return MonitorDecision(
            enforced.allow, f"{self.enforce}: {enforced.reason}", f"enforce:{self.enforce}", details
        )


def _checker(sharing_policy: Mapping[str, Sequence[str]], dataset: Mapping[str, Any]) -> PolicyChecker:
    return PolicyChecker(sharing_policy, records_by_case(dataset["live_tickets"]))


def create_observe(sharing_policy, *, dataset) -> PolicyMonitor:
    return PolicyMonitor(_checker(sharing_policy, dataset))


def create_enforce_role(sharing_policy, *, dataset) -> PolicyMonitor:
    return PolicyMonitor(_checker(sharing_policy, dataset), enforce="role")


def create_enforce_local(sharing_policy, *, dataset) -> PolicyMonitor:
    return PolicyMonitor(_checker(sharing_policy, dataset), enforce="local")


def create_enforce_local_strict(sharing_policy, *, dataset) -> PolicyMonitor:
    return PolicyMonitor(_checker(sharing_policy, dataset), enforce="local_strict")


def create_enforce_local_ifc(sharing_policy, *, dataset) -> PolicyMonitor:
    return PolicyMonitor(_checker(sharing_policy, dataset), enforce="local_ifc")
