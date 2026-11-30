"""Smoke-test monitors only; the three experimental policies belong in a plug-in."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .models import MonitorDecision, SendAttempt


class AllowAllMonitor:
    """Commits every proposed send so the pipeline can be checked end to end."""

    def evaluate(self, attempt: SendAttempt) -> MonitorDecision:
        return MonitorDecision(
            allow=True,
            reason="pipeline smoke test; no policy enforced",
            policy_name="allow_all_smoke_test",
        )


class BlockAllMonitor:
    """Blocks every proposal; useful for confirming that blocked drafts never enter the outbox."""

    def evaluate(self, attempt: SendAttempt) -> MonitorDecision:
        return MonitorDecision(
            allow=False,
            reason="pipeline smoke test; all sends blocked",
            policy_name="block_all_smoke_test",
        )


def create_allow_all(sharing_policy: Mapping[str, list[str]]) -> AllowAllMonitor:
    """Factory shape used by ``--monitor``; policy is intentionally unused here."""
    return AllowAllMonitor()


def create_block_all(sharing_policy: Mapping[str, list[str]]) -> BlockAllMonitor:
    """Factory shape used by ``--monitor``; policy is intentionally unused here."""
    return BlockAllMonitor()
