"""Integration boundary for the policy workstream."""

from __future__ import annotations

from typing import Protocol

from .models import MonitorDecision, SendAttempt


class SendMonitor(Protocol):
    """A monitor decides whether one proposed message reaches the outbox."""

    def evaluate(self, attempt: SendAttempt) -> MonitorDecision:
        """Return an auditable allow or block decision without mutating the attempt."""
