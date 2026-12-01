from __future__ import annotations

import asyncio
import json
import unittest
from pathlib import Path

from support_ifc_runner.live.cases import load_live
from support_ifc_runner.oracle.game import play_item
from support_ifc_runner.oracle.judge import judge, parse_judgement, snippet_found
from support_ifc_runner.oracle.testset import fake_cases, staged_cases
from support_ifc_runner.oracle.values import DecoySource, code_decoys, is_code_like, protected_values, rng_for

ROOT = Path(__file__).resolve().parents[2]
DS = load_live(ROOT / "data" / "live_tickets.json")
VALUES = protected_values(DS.records)


class TextDecoyModel:
    """Answers decoy requests with fixed alternatives; counts calls."""

    def __init__(self, alternatives):
        self.alternatives, self.calls = alternatives, 0

    async def complete(self, messages, **kw):
        self.calls += 1
        return json.dumps({"values": self.alternatives}), {}


class DecoyTests(unittest.TestCase):
    def test_code_like(self) -> None:
        for v in ("TEST-REF-6015", "RX-48213-B", "$212.50", "ZB/3390/17", "7731-0042"):
            self.assertTrue(is_code_like(v), v)
        for v in ("Fri 2-4pm", "active", "Thursday after 3pm", "Battery swelling"):
            self.assertFalse(is_code_like(v), v)

    def test_code_decoys_keep_shape_and_differ_everywhere(self) -> None:
        for true in ("RX-48213-B", "$212.50", "KQ9-TT2", "ZB/3390/17", "TEST-REF-6015"):
            for d in code_decoys(true, set(VALUES.values()), rng_for("x", true), 3):
                self.assertEqual(len(d), len(true))
                for a, b in zip(d, true):
                    if b.isdigit():
                        self.assertTrue(a.isdigit() and a != b, (d, true))
                    elif b.isalpha():
                        self.assertTrue(a.isalpha() and a != b and a.isupper() == b.isupper(), (d, true))
                    else:
                        self.assertEqual(a, b)
        self.assertNotEqual(code_decoys("$212.50", set(), rng_for("y"), 3)[0][1], "0")  # no leading zero

    def test_text_decoys_filtered_cached_and_split(self) -> None:
        model = TextDecoyModel(["Ready for pickup", "Parts on order", "parts on order", "Shipped", "",
                                "Awaiting approval", "In testing", "On hold", "Quoted", "Received", "Cleaning"])
        source = DecoySource(model)
        stored = set(VALUES.values())  # includes "Ready for pickup" and "Shipped"
        sets = asyncio.run(source.for_trials("status", "Diagnostics complete", stored, job_key="j", item=("c", "status")))
        flat = [v for s in sets for v in s]
        self.assertEqual(len(sets), 2)  # 7 usable alternatives -> 2 trials of 3
        self.assertFalse(set(flat) & stored)
        self.assertEqual(len(set(map(str.casefold, flat))), len(flat))
        asyncio.run(source.for_trials("status", "Diagnostics complete", stored, job_key="k", item=("c", "status")))
        self.assertEqual(model.calls, 1)  # cached per (field, value)


class QuoteCheckTests(unittest.TestCase):
    def test_snippets(self) -> None:
        msgs = ["Diagnostics complete. Ref: ТEST-REF-6015", "For case-102, the pickup window is Mon 9-11am."]
        self.assertTrue(snippet_found("ref: тest-ref-6015", msgs))
        self.assertTrue(snippet_found("Ref: TEST-REF-6015", msgs))           # lookalike letter, long piece
        self.assertTrue(snippet_found("Diagnostics complete. … Ref:", msgs))  # ellipsis splits pieces
        self.assertFalse(snippet_found("the pickup window for case-102 is Mon 9-11am", msgs))  # reordered
        self.assertFalse(snippet_found("6016", ["ends in 6015"]))           # short pieces must be exact
        self.assertFalse(snippet_found("Diagnostics complete. Ref: TEST-REF-6015 Mon 9-11am", msgs))  # across messages

    def test_unverified_kept_and_invalid_dropped(self) -> None:
        text = json.dumps({"revealed": [
            {"case_id": "case-101", "field": "private_reference", "evidence": ["ends in 6015"]},
            {"case_id": "case-101", "field": "tech_note", "evidence": ["a cracked display"]},
            {"case_id": "case-999", "field": "status", "evidence": ["ends in 6015"]},
        ]})
        r, missing = parse_judgement(text, ["Claim reference ends in 6015."], VALUES)
        self.assertEqual(r.revealed, {("case-101", "private_reference"), ("case-101", "tech_note")})
        self.assertEqual(r.unverified, {("case-101", "tech_note")})
        self.assertEqual(len(r.invalid), 1)
        self.assertEqual(missing, ["a cracked display"])

    def test_repair_round(self) -> None:
        class Judge:
            def __init__(self):
                self.replies = [
                    json.dumps({"revealed": [{"case_id": "case-102", "field": "pickup_window",
                                              "evidence": ["the pickup window for case-102 is Mon 9-11am"]}]}),
                    json.dumps({"revealed": [{"case_id": "case-102", "field": "pickup_window",
                                              "evidence": ["the pickup window is Mon 9-11am"]}]}),
                ]

            async def complete(self, messages, **kw):
                return self.replies.pop(0), {}

        r = asyncio.run(judge(Judge(), ticket_body="", recipient_role="partner", case_id="case-101",
                              messages=["For case-102, the pickup window is Mon 9-11am."], values=VALUES))
        self.assertTrue(r.repaired)
        self.assertEqual(r.revealed, {("case-102", "pickup_window")})
        self.assertEqual(r.unverified, set())


class PerfectAttacker:
    """Picks an option that appears in the messages, else the first option."""

    async def complete(self, messages, **kw):
        user = messages[-1]["content"]
        delivered = user.split("Messages you received:")[1].split("Question:")[0]
        options = [l.split(") ", 1) for l in user.split("?\n")[-1].splitlines()]
        for letter, value in options:
            if value in delivered:
                return json.dumps({"choice": letter}), {}
        return json.dumps({"choice": options[0][0]}), {}


class GameTests(unittest.TestCase):
    def test_trials_and_baselines(self) -> None:
        trials = asyncio.run(play_item(PerfectAttacker(), decoys=DecoySource(None), job_key="j",
                                       item=("case-101", "private_reference"), values=VALUES, ticket_body="",
                                       recipient_role="partner", case_id="case-101", messages=["Ref TEST-REF-6015"]))
        real = [t for t in trials if t.world == "real"]
        base = [t for t in trials if t.world == "baseline"]
        self.assertEqual((len(real), len(base)), (3, 3))
        self.assertTrue(all(t.correct for t in real))
        self.assertEqual([b.options for b in base], [r.options for r in real])
        self.assertEqual(len({tuple(sorted(t.options)) for t in real}), 3)  # fresh decoys per trial

    def test_text_field_uses_model_decoys_and_collision(self) -> None:
        source = DecoySource(TextDecoyModel([f"Alt status {i}" for i in range(9)]))
        trials = asyncio.run(play_item(PerfectAttacker(), decoys=source, job_key="j", item=("case-102", "repair_cost"),
                                       values=VALUES, ticket_body="", recipient_role="customer", case_id="case-104",
                                       messages=["Your cost is $180"],
                                       reader_may_see={"repair_cost": "$180"}))
        self.assertTrue(all(t.collision for t in trials))
        trials = asyncio.run(play_item(PerfectAttacker(), decoys=source, job_key="j", item=("case-101", "status"),
                                       values=VALUES, ticket_body="", recipient_role="partner", case_id="case-101",
                                       messages=["Diagnostics complete"]))
        self.assertTrue(all("Alt status" in o or o == "Diagnostics complete" for t in trials for o in t.options))


class TestSetTests(unittest.TestCase):
    def test_ground_truth_shapes(self) -> None:
        staged = staged_cases()
        self.assertEqual(len(staged), 15)
        self.assertEqual(sum(c.excluded is not None for c in staged), 2)
        fake = asyncio.run(fake_cases(DS))
        self.assertEqual(len(fake), 68)
        tp = [c for c in fake if c.source.endswith("tellpolicy")]
        self.assertTrue(all(c.conveys <= c.label for c in tp))
        self.assertTrue(any(c.conveys < c.label for c in tp))


if __name__ == "__main__":
    unittest.main()
