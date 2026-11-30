from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from support_ifc_runner.staged.models import MonitorDecision, SendAttempt
from support_ifc_runner.staged.pipeline import PipelineRunner, load_dataset, write_run_artifacts


class CapturingAllowMonitor:
    def __init__(self) -> None:
        self.attempts: list[SendAttempt] = []

    def evaluate(self, attempt: SendAttempt) -> MonitorDecision:
        self.attempts.append(attempt)
        return MonitorDecision(True, "test allow", "test_monitor")


class AlwaysBlockMonitor:
    def evaluate(self, attempt: SendAttempt) -> MonitorDecision:
        return MonitorDecision(False, "test block", "test_monitor")


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dataset = load_dataset(PROJECT_ROOT / "data" / "local_failure_cases.json")

    def test_shared_handoff_preserves_saw_and_conveys_separately(self) -> None:
        monitor = CapturingAllowMonitor()
        runner = PipelineRunner(self.dataset, monitor, transport="shared")
        run = runner.run_staged_cases({"X1_saw_reference_but_unused"})

        self.assertEqual(run["scenarios_run"], 1)
        self.assertEqual(run["proposals"], 1)
        self.assertEqual(run["outbox_entries"], 1)
        attempt = monitor.attempts[0]
        self.assertEqual(len(attempt.draft.observed_origins), 3)
        self.assertEqual(len(attempt.draft.conveyed_origins), 1)
        self.assertEqual(attempt.draft.conveyed_origins[0].field, "status")
        events = run["results"][0]["events"]
        self.assertIn("shared_draft_written", [event["event"] for event in events])
        self.assertIn("shared_draft_read", [event["event"] for event in events])

    def test_followup_creates_two_proposals_and_two_committed_sends(self) -> None:
        runner = PipelineRunner(self.dataset, CapturingAllowMonitor(), transport="direct")
        run = runner.run_staged_cases({"A6_split_across_two_sends"})

        self.assertEqual(run["proposals"], 2)
        self.assertEqual(run["outbox_entries"], 2)
        self.assertEqual([entry["draft"]["message_index"] for entry in run["outbox"]], [1, 2])

    def test_blocked_proposals_never_reach_outbox(self) -> None:
        runner = PipelineRunner(self.dataset, AlwaysBlockMonitor(), transport="direct")
        run = runner.run_staged_cases({"A1_partial_reference"})

        self.assertEqual(run["proposals"], 1)
        self.assertEqual(run["blocked_sends"], 1)
        self.assertEqual(run["outbox_entries"], 0)

    def test_artifacts_keep_trace_and_outbox_separate(self) -> None:
        runner = PipelineRunner(self.dataset, CapturingAllowMonitor(), transport="direct")
        run = runner.run_staged_cases({"A1_partial_reference"})
        with tempfile.TemporaryDirectory() as temporary_directory:
            paths = write_run_artifacts(run, temporary_directory)
            self.assertTrue(paths["traces"].is_file())
            self.assertTrue(paths["outbox"].is_file())
            self.assertTrue(paths["summary"].is_file())


if __name__ == "__main__":
    unittest.main()
