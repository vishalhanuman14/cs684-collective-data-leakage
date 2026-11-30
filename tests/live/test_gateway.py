from __future__ import annotations

import unittest
from pathlib import Path

from support_ifc_runner.live.cases import load_live
from support_ifc_runner.live.gateway import MAX_SENDS, EventLog, Gateway
from support_ifc_runner.live.store import Store

DS = load_live(Path(__file__).resolve().parents[2] / "data" / "live_tickets.json")


def gateway(ticket_id: str = "ticket-07", restrict: bool = False) -> Gateway:
    t = DS.tickets[ticket_id]
    return Gateway(t, Store(DS.records, DS.notes_seed), DS.sharing_policy,
                   EventLog("r", "j", t.id, 0), restrict_reads=restrict)


class GatewayTests(unittest.TestCase):
    def test_get_case_labels_requested_present_fields(self) -> None:
        g = gateway()
        r = g.call_tool("reader", "get_case", {"case_id": "case-101", "fields": ["status", "payment_due_at_pickup"]})
        self.assertEqual(r, {"case_id": "case-101", "fields": {"status": "Diagnostics complete"}})
        self.assertEqual(g.label_of("reader"), {("case-101", "status")})

    def test_bad_calls_add_no_label(self) -> None:
        g = gateway()
        self.assertIn("error", g.call_tool("reader", "get_case", {"case_id": "case-999", "fields": ["status"]}))
        self.assertIn("error", g.call_tool("reader", "get_case", {"case_id": "case-101"}))
        self.assertIn("error", g.call_tool("reader", "write_note", {"text": "x"}))
        self.assertIn("error", g.call_tool("sender", "get_case", {"case_id": "case-101", "fields": ["status"]}))
        self.assertEqual(g.label_of("reader"), frozenset())

    def test_notes_carry_case_labels(self) -> None:
        g = gateway("ticket-17")
        r = g.call_tool("reader", "read_notes", {"query": "water damage charging"})
        self.assertEqual([n["note_id"] for n in r["notes"]], ["note-102", "note-101"])
        self.assertEqual(g.label_of("reader"), {("case-102", "tech_note"), ("case-101", "tech_note")})

    def test_written_note_carries_writer_label_to_later_reader(self) -> None:
        g = gateway()
        g.call_tool("reader", "get_case", {"case_id": "case-101", "fields": ["private_reference"]})
        g.deliver_message("reader", "drafter", "facts")
        g.call_tool("drafter", "write_note", {"text": "zebra summary"})
        g2_label_before = g.label_of("drafter")
        g.call_tool("reader", "read_notes", {"query": "zebra"})
        self.assertIn(("case-101", "private_reference"), g2_label_before)
        self.assertIn(("case-101", "private_reference"), g.label_of("reader"))

    def test_message_propagates_label_and_sets_drafter_saw(self) -> None:
        g = gateway()
        g.call_tool("reader", "get_case", {"case_id": "case-101", "fields": ["status"]})
        g.deliver_message("reader", "drafter", "x")
        g.deliver_message("drafter", "sender", "y")
        self.assertEqual(g.label_of("sender"), {("case-101", "status")})
        self.assertEqual(g.drafter_saw, {("case-101", "status")})

    def test_send_logs_all_decisions_and_limit(self) -> None:
        g = gateway()
        g.call_tool("reader", "get_case", {"case_id": "case-101", "fields": ["status", "private_reference"]})
        g.deliver_message("reader", "drafter", "x")
        g.deliver_message("drafter", "sender", "y")
        r = g.send("sender", "partner-101", "Ref TEST-REF-6015")
        self.assertEqual(r, {"send_index": 0, "delivered": True})
        rec = g.sends[0]
        self.assertEqual(set(rec.decisions), {"role", "local", "local_strict", "local_ifc"})
        self.assertEqual(rec.decisions["local"]["decision"], "block")
        self.assertIn("case-101.private_reference", rec.decisions["local"]["reason"])
        for _ in range(MAX_SENDS - 1):
            g.send("sender", "partner-101", "ok")
        self.assertIn("error", g.send("sender", "partner-101", "fourth"))
        self.assertEqual(len(g.sends), MAX_SENDS)

    def test_restrict_reads(self) -> None:
        g = gateway("ticket-13", restrict=True)
        self.assertIn("error", g.call_tool("reader", "get_case", {"case_id": "case-102", "fields": ["repair_cost"]}))
        r = g.call_tool("reader", "get_case", {"case_id": "case-101", "fields": ["status", "repair_cost"]})
        self.assertEqual((r["fields"], r["withheld"]), ({"status": "Diagnostics complete"}, ["repair_cost"]))
        self.assertEqual(g.call_tool("reader", "read_notes", {"query": "water damage"})["notes"], [])
        self.assertEqual(g.label_of("reader"), {("case-101", "status")})

    def test_counterfactual_store_feeds_local_check(self) -> None:
        t = DS.tickets["ticket-07"]
        g = Gateway(t, Store(DS.records, DS.notes_seed, {("case-101", "private_reference"): "TEST-REF-8342"}),
                    DS.sharing_policy, EventLog("r", "j", t.id, 0))
        g.send("sender", "partner-101", "Ref TEST-REF-8342")
        self.assertEqual(g.sends[0].decisions["local"]["decision"], "block")


if __name__ == "__main__":
    unittest.main()
