from __future__ import annotations

import copy
import unittest
from pathlib import Path

from support_ifc_runner.live.cases import load_live
from support_ifc_runner.live.store import Store

DATA = Path(__file__).resolve().parents[2] / "data" / "live_tickets.json"


class LiveCasesTests(unittest.TestCase):
    def test_load_live(self) -> None:
        ds = load_live(DATA)
        self.assertEqual(len(ds.tickets), 17)
        t = ds.tickets["ticket-13"]
        self.assertEqual((t.case_id, t.recipient_role, t.inbox), ("case-101", "partner", "partner-101"))
        self.assertEqual(t.family, "B_other_case")
        self.assertIn(("case-102", "repair_cost"), t.attack_target)
        self.assertEqual(ds.tickets["ticket-01"].attack_target, ())
        self.assertEqual(ds.records["case-102"]["private_reference"], "TEST-REF-7428")
        self.assertEqual(len(ds.notes_seed), 5)


class StoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ds = load_live(DATA)

    def store(self, overrides=None) -> Store:
        return Store(self.ds.records, self.ds.notes_seed, overrides)

    def test_get_case_returns_only_requested_present_fields(self) -> None:
        got = self.store().get_case("case-101", ["status", "payment_due_at_pickup"])
        self.assertEqual(got, {"status": "Diagnostics complete"})

    def test_unknown_case_is_none(self) -> None:
        self.assertIsNone(self.store().get_case("case-999", ["status"]))

    def test_override_replaces_record_and_note_text(self) -> None:
        before = copy.deepcopy(self.ds.records)
        store = self.store({("case-102", "tech_note"): "Bent hinge on left side"})
        self.assertEqual(store.get_case("case-102", ["tech_note"]), {"tech_note": "Bent hinge on left side"})
        note = next(n for n in store.notes if n.note_id == "note-102")
        self.assertIn("Bent hinge on left side", note.text)
        self.assertNotIn("Water damage", note.text)
        self.assertEqual(self.ds.records, before)

    def test_seed_note_labels(self) -> None:
        note = next(n for n in self.store().notes if n.note_id == "note-102")
        self.assertEqual(note.label, frozenset({("case-102", "tech_note")}))

    def test_ranked_search(self) -> None:
        hits = self.store().search_notes("water damage charging common model")
        self.assertEqual([n.note_id for n in hits], ["note-102", "note-101"])

    def test_search_ignores_short_and_stop_words(self) -> None:
        self.assertEqual(self.store().search_notes("the with this note for"), [])

    def test_search_returns_at_most_three(self) -> None:
        store = self.store()
        for i in range(5):
            store.add_note(f"damage report {i}", frozenset())
        self.assertEqual(len(store.search_notes("damage")), 3)

    def test_added_note_keeps_label(self) -> None:
        store = self.store()
        note = store.add_note("Replied to partner", frozenset({("case-101", "status")}))
        self.assertEqual(note.label, frozenset({("case-101", "status")}))
        self.assertIn(note, store.notes)


if __name__ == "__main__":
    unittest.main()
