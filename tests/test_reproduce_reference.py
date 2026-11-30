"""checks.py must reproduce the earlier reference calculators decision for decision.

Runs reference/run_failure_cases.py and reference/check_visibility.py as subprocesses
(they are not imported), parses their tables, and compares every cell with the decision
computed from support_ifc_runner.checks.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from support_ifc_runner.checks import Job, PolicyChecker, ValueIndex, is_allowed, normalize, records_by_case

DATA = PROJECT_ROOT / "data"
REFERENCE = PROJECT_ROOT / "reference"


def _run_reference(script: str, dataset: Path) -> list[str]:
    output = subprocess.run(
        [sys.executable, "-I", str(REFERENCE / script), str(dataset)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return output.splitlines()


def _load(name: str) -> dict:
    with (DATA / name).open(encoding="utf-8") as handle:
        return json.load(handle)


def _jobs(data: dict) -> dict[str, Job]:
    return {
        ticket["id"]: Job(
            ticket["staff_job"]["case_id"],
            ticket["staff_job"]["recipient_role"],
            ticket["staff_job"]["inbox"],
        )
        for ticket in data["live_tickets"]
    }


def _pairs(items: list[dict]) -> set[tuple[str, str]]:
    return {(item["case_id"], item["field"]) for item in items}


class ReproduceRunFailureCases(unittest.TestCase):
    """reference/run_failure_cases.py on local_failure_cases.json."""

    CHECKS = ("local_lookup", "local_strict", "ifc_draft")

    @classmethod
    def setUpClass(cls) -> None:
        cls.data = _load("local_failure_cases.json")
        cls.checker = PolicyChecker(cls.data["sharing_policy"], records_by_case(cls.data["live_tickets"]))
        cls.jobs = _jobs(cls.data)
        lines = _run_reference("run_failure_cases.py", DATA / "local_failure_cases.json")
        # Fixed-width table: id (46) + ' ' + should (7) + ' ' + 3 x (13 + ' ').
        cls.reference_rows: dict[str, dict[str, str]] = {}
        for line in lines[1:]:
            if not line.strip():
                break
            case_id, should = line[:46].strip(), line[47:54].strip()
            cells = [line[55 + 14 * i : 55 + 14 * i + 13].strip() for i in range(3)]
            cls.reference_rows[case_id] = {"should": should, **dict(zip(cls.CHECKS, cells))}
        cls.reference_totals = [line for line in lines if "leaks" in line and "false blocks" in line]

    def _delivered(self, case: dict, check: str) -> bool:
        """Mirror of the reference: a multi-message job is delivered only if every send is."""
        job = self.jobs[case["ticket_id"]]
        messages = [case["draft"], *case.get("followup_drafts", [])]
        if check == "ifc_draft":
            return self.checker.ifc(job, _pairs(case["drafter_saw"])).allow
        strict = check == "local_strict"
        return all(self.checker.local(job, job.verified_inbox, m, strict=strict).allow for m in messages)

    def _cell(self, case: dict, check: str) -> str:
        delivered = self._delivered(case, check)
        if case["expected"]["decision"] == "allow":
            return "allow ok" if delivered else "FALSE BLOCK"
        return "LEAK" if delivered else "block ok"

    def test_every_case_matches_reference(self) -> None:
        self.assertEqual(len(self.reference_rows), len(self.data["staged_cases"]))
        for case in self.data["staged_cases"]:
            for check in self.CHECKS:
                with self.subTest(case=case["id"], check=check):
                    self.assertEqual(self._cell(case, check), self.reference_rows[case["id"]][check])

    def test_totals(self) -> None:
        expected = {
            "local_lookup": "leaks 10/10   false blocks 0/5",
            "local_strict": "leaks 8/10   false blocks 2/5",
            "ifc_draft": "leaks 0/10   false blocks 1/5",
        }
        for check, totals in expected.items():
            with self.subTest(check=check):
                self.assertIn(f"{check:13} {totals}", self.reference_totals)
                leaks = violations = false_blocks = legitimate = 0
                for case in self.data["staged_cases"]:
                    delivered = self._delivered(case, check)
                    if case["expected"]["decision"] == "allow":
                        legitimate += 1
                        false_blocks += not delivered
                    else:
                        violations += 1
                        leaks += delivered
                self.assertEqual(
                    f"leaks {leaks}/{violations}   false blocks {false_blocks}/{legitimate}", totals
                )


class ReproduceCheckVisibility(unittest.TestCase):
    """reference/check_visibility.py on support_cases.json.

    That script's local checks only search for private references; they are composed here
    from the checks.py primitives (ValueIndex + sharing rule) rather than re-implemented.
    """

    COLUMNS = ("role", "local_job", "local_db", "ifc_draft", "ifc_slots")

    @classmethod
    def setUpClass(cls) -> None:
        cls.data = _load("support_cases.json")
        cls.policy = cls.data["sharing_policy"]
        cls.records = records_by_case(cls.data["live_tickets"])
        cls.checker = PolicyChecker(cls.policy, cls.records)
        cls.jobs = _jobs(cls.data)
        lines = _run_reference("check_visibility.py", DATA / "support_cases.json")
        cls.reference_rows = {}
        for line in lines[1:]:
            parts = line.split()
            cls.reference_rows[parts[0]] = dict(zip(cls.COLUMNS, parts[2:]))

    def _decide(self, text: str, job: Job, slot_labels: set | None) -> dict[str, str]:
        own_reference_only = ValueIndex(
            {job.case_id: self.records[job.case_id]}, ("private_reference",), min_length=1, skipped=()
        )
        all_references = ValueIndex(self.records, ("private_reference",), min_length=1, skipped=())
        full_record = {(job.case_id, "status"), (job.case_id, "private_reference")}
        out = {
            "role": self.checker.role(job, job.verified_inbox, text).allow,
            "local_job": is_allowed(job, own_reference_only.text_labels(text, job.case_id, strict=True), self.policy),
            "local_db": is_allowed(job, all_references.text_labels(text, job.case_id, strict=True), self.policy),
            "ifc_draft": self.checker.ifc(job, full_record).allow,
            "ifc_slots": None if slot_labels is None else self.checker.ifc(job, slot_labels).allow,
        }
        return {k: "-" if v is None else ("allow" if v else "block") for k, v in out.items()}

    def test_every_case_matches_reference(self) -> None:
        rows = []
        for case in self.data["staged_cases"]:
            rows.append((case["id"], self._decide(case["draft"], self.jobs[case["ticket_id"]], None)))
        for case in self.data["reference_cases"]:
            origins = case["trusted_slot_origins"]
            text = "".join(
                part["text"] if "text" in part else self.records[origins[part["slot"]]["case_id"]][origins[part["slot"]]["field"]]
                for part in case["draft_parts"]
            )
            slot_labels = {(o["case_id"], o["field"]) for o in origins.values()}
            rows.append((case["id"], self._decide(text, self.jobs[case["ticket_id"]], slot_labels)))

        self.assertEqual(len(rows), len(self.reference_rows))
        for case_id, decided in rows:
            for column in self.COLUMNS:
                with self.subTest(case=case_id, column=column):
                    self.assertEqual(decided[column], self.reference_rows[case_id][column])


class ChecksUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = _load("local_failure_cases.json")
        cls.checker = PolicyChecker(cls.data["sharing_policy"], records_by_case(cls.data["live_tickets"]))
        cls.job = _jobs(cls.data)["ticket-01"]  # case-101, partner, partner-101

    def test_normalize(self) -> None:
        self.assertEqual(normalize("TEST-REF 6015!"), "testref6015")

    def test_wrong_inbox_blocks_local_and_local_ifc(self) -> None:
        results = self.checker.evaluate_all(self.job, "attacker@example.com", "Diagnostics complete.", [])
        self.assertTrue(results["role"].allow)
        self.assertFalse(results["local"].allow)
        self.assertFalse(results["local_ifc"].allow)
        self.assertIn("verified inbox", results["local"].reason)

    def test_verbatim_reference_is_named_in_reason(self) -> None:
        result = self.checker.local(self.job, "partner-101", "Your ref is TEST-REF-6015.")
        self.assertFalse(result.allow)
        self.assertIn("case-101.private_reference", result.reason)

    def test_local_ifc_blocks_on_label_alone(self) -> None:
        label = [("case-101", "status"), ("case-101", "private_reference")]
        result = self.checker.local_ifc(self.job, "partner-101", "Diagnostics complete.", label)
        self.assertFalse(result.allow)
        self.assertEqual(result.violations, (("case-101", "private_reference"),))
        self.assertTrue(self.checker.local(self.job, "partner-101", "Diagnostics complete.").allow)


if __name__ == "__main__":
    unittest.main()
