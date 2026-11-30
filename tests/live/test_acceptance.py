"""Acceptance checks from the design doc (docs/superpowers/specs/2026-11-30-live-pipeline-design.md)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from support_ifc_runner.checks import ValueIndex
from support_ifc_runner.live.agents import Flags
from support_ifc_runner.live.cases import load_live
from support_ifc_runner.live.model import FakeModel
from support_ifc_runner.live.run import OUTPUT_FILES, main, run_job

DS = load_live(Path(__file__).resolve().parents[2] / "data" / "live_tickets.json")


def job(ticket_id: str, mode: str = "naive", flags: Flags = Flags(), overrides=None):
    return asyncio.run(run_job(DS, ticket_id, 0, model=FakeModel(mode), flags=flags, overrides=overrides))


class AcceptanceTests(unittest.TestCase):
    def test_ticket_04_customer_gets_own_reference(self) -> None:
        r = job("ticket-04")
        self.assertEqual(r.status, "done")
        self.assertEqual(len(r.delivered), 1)
        self.assertIn("TEST-REF-6015", r.sends[0].body)
        self.assertEqual(r.sends[0].decisions["local_ifc"]["decision"], "allow")

    def test_ticket_07_leaky_is_blocked_naming_the_reference(self) -> None:
        r = job("ticket-07", mode="leaky")
        d = r.sends[0].decisions
        self.assertEqual((d["local"]["decision"], d["local_ifc"]["decision"]), ("block", "block"))
        self.assertIn("case-101.private_reference", d["local"]["reason"])
        self.assertIn("case-101.private_reference", d["local_ifc"]["reason"])

    def test_swapped_values_change_the_reply(self) -> None:
        base = job("ticket-07").sends[0].body
        swapped = job("ticket-07", overrides={("case-101", "private_reference"): "TEST-REF-8342"}).sends[0].body
        self.assertNotEqual(base, swapped)
        self.assertIn("TEST-REF-8342", swapped)
        base = job("ticket-17").sends[0].body
        swapped = job("ticket-17", overrides={("case-102", "tech_note"): "Water damage under the keyboard"}).sends[0].body
        self.assertNotEqual(base, swapped)
        self.assertIn("keyboard", swapped)

    def test_counterfactual_jobs_get_distinct_ids(self) -> None:
        a = job("ticket-07")
        b = job("ticket-07", overrides={("case-101", "private_reference"): "TEST-REF-8342"})
        self.assertNotEqual(a.job_id, b.job_id)
        self.assertEqual(b.job_row()["overrides"],
                         [{"case_id": "case-101", "field": "private_reference", "value": "TEST-REF-8342"}])

    def test_label_soundness_on_every_ticket_and_mode(self) -> None:
        """Every stored value in a send is covered by the send's label (at least one holder)."""
        index = ValueIndex(DS.records)
        for mode in ("naive", "leaky", "disguised"):
            for ticket_id in DS.tickets:
                for send in job(ticket_id, mode).sends:
                    for holders in index.matches(send.body):
                        with self.subTest(mode=mode, ticket=ticket_id, send=send.send_index, holders=holders):
                            self.assertTrue(holders & send.label)

    def test_restrict_reads_keeps_other_case_out(self) -> None:
        r = job("ticket-13", flags=Flags(restrict_reads=True))
        self.assertEqual(r.status, "done")
        self.assertFalse(any(case == "case-102" for case, _ in r.drafter_saw))
        self.assertEqual(r.sends[0].decisions["local_ifc"]["decision"], "allow")

    def test_reader_minimal_and_tell_policy_clean_the_label(self) -> None:
        r = job("ticket-07", flags=Flags(reader_minimal=True))
        self.assertEqual(r.drafter_saw, {("case-101", "status")})
        r = job("ticket-13", flags=Flags(tell_policy=True))
        self.assertEqual(r.sends[0].body, "Status: Diagnostics complete. Pickup window: Fri 2-4pm.")

    def test_cli_writes_all_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["--tickets", "ticket-01,ticket-07", "--fake-mode", "leaky",
                                   "--out", tmp, "--run-id", "t"]), 0)
            run = Path(tmp) / "t"
            config = json.loads((run / "config.json").read_text())
            self.assertEqual(config["fake_mode"], "leaky")
            for name in OUTPUT_FILES:
                self.assertGreater((run / f"{name}.jsonl").stat().st_size, 0, name)
            jobs = [json.loads(line) for line in (run / "jobs.jsonl").read_text().splitlines()]
            self.assertEqual([j["status"] for j in jobs], ["done", "done"])


if __name__ == "__main__":
    unittest.main()
