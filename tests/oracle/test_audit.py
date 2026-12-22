from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from support_ifc_runner.oracle.audit import kappa, score


class AuditTests(unittest.TestCase):
    def test_kappa(self) -> None:
        self.assertEqual(kappa([(True, True), (False, False)]), 1.0)
        self.assertEqual(kappa([(True, False), (False, True)]), -1.0)
        self.assertEqual(kappa([(True, True), (True, False), (False, False), (False, False)]), 0.5)
        self.assertIsNone(kappa([]))

    def test_score_reads_ticks(self) -> None:
        key = [{"id": "A01", "items": [
            {"item": "case-101.private_reference", "value": "X", "judge": True, "game": "leak"},
            {"item": "case-101.tech_note", "value": "Y", "judge": True, "game": None},
            {"item": "case-101.warranty", "value": "active", "judge": False, "game": "set-aside"}]}]
        md = ("## A01\n- [x] case-101 · private reference: `X`\n- [ ] case-101 · tech note: `Y`\n"
              "- [X] case-101 · warranty: `active`\n")
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "answer_key.json").write_text(json.dumps(key))
            (Path(d) / "AUDIT.md").write_text(md)
            r = score(Path(d))
        self.assertEqual(r["judge_items"]["agree"], 1)
        self.assertEqual(len(r["judge_disagreements"]), 2)
        self.assertEqual(r["game_items"]["n"], 1)  # only decided game items count
        self.assertEqual(r["judge_jobs"]["agree"], 1)


if __name__ == "__main__":
    unittest.main()
