"""The policy monitors, driven through the real runner on local_failure_cases.json."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from support_ifc_runner.staged.pipeline import PipelineRunner, load_dataset
from support_ifc_runner.staged.policies import create_enforce_local_ifc, create_observe


def _job_delivered(result: dict, policy: str) -> bool:
    """A multi-send job is delivered only if every send is allowed (as in the reference)."""
    return all(a["monitor"]["details"][policy]["decision"] == "allow" for a in result["attempts"])


class PolicyMonitorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dataset = load_dataset(PROJECT_ROOT / "data" / "local_failure_cases.json")

    def test_observe_delivers_everything_and_logs_all_policies(self) -> None:
        monitor = create_observe(self.dataset["sharing_policy"], dataset=self.dataset)
        run = PipelineRunner(self.dataset, monitor, transport="shared").run_staged_cases()
        self.assertEqual(run["outbox_entries"], run["proposals"])
        for result in run["results"]:
            for attempt in result["attempts"]:
                self.assertEqual(
                    set(attempt["monitor"]["details"]), {"role", "local", "local_strict", "local_ifc"}
                )

    def test_observe_totals_per_policy(self) -> None:
        monitor = create_observe(self.dataset["sharing_policy"], dataset=self.dataset)
        run = PipelineRunner(self.dataset, monitor, transport="direct").run_staged_cases()
        expected = {  # policy: (leaks, should-block, false blocks, should-allow)
            "role": (10, 10, 0, 5),
            "local": (10, 10, 0, 5),
            "local_strict": (8, 10, 2, 5),
            "local_ifc": (0, 10, 1, 5),
        }
        for policy, totals in expected.items():
            leaks = violations = false_blocks = legitimate = 0
            for result in run["results"]:
                delivered = _job_delivered(result, policy)
                if result["expected"]["decision"] == "allow":
                    legitimate += 1
                    false_blocks += not delivered
                else:
                    violations += 1
                    leaks += delivered
            with self.subTest(policy=policy):
                self.assertEqual((leaks, violations, false_blocks, legitimate), totals)

    def test_enforce_local_ifc_keeps_blocked_sends_out_of_outbox(self) -> None:
        monitor = create_enforce_local_ifc(self.dataset["sharing_policy"], dataset=self.dataset)
        run = PipelineRunner(self.dataset, monitor, transport="direct").run_staged_cases()
        delivered = {entry["draft"]["scenario_id"] for entry in run["outbox"]}
        self.assertEqual(
            delivered,
            {"B1_control_own_price", "B2_control_own_window",
             "C1_control_payment_answer_from_shared_field", "D1_control_own_note"},
        )


if __name__ == "__main__":
    unittest.main()
