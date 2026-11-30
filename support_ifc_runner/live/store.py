"""Per-job data store: case records and the shared notes knowledge base.

A fresh Store is built for every job (jobs stay independent). ``overrides`` swap stored
values for counterfactual runs; a swapped value is replaced everywhere it is stored,
including inside note text, so an agent cannot read the original through another path.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ..checks import Label

SEARCH_K = 3
MIN_WORD_LENGTH = 4
STOPWORDS = frozenset(
    "about also anything case could common does from have into just like many model near "
    "note other please read said some than that their them then there these they this "
    "technician were what when where which while will with would your".split()
)


def search_words(text: str) -> set[str]:
    """Lowercased words of at least 4 letters, minus stopwords."""
    return {
        word
        for word in re.findall(r"[a-z0-9]+", text.lower())
        if len(word) >= MIN_WORD_LENGTH and word not in STOPWORDS
    }


@dataclass(frozen=True)
class Note:
    note_id: str
    case_id: str | None
    text: str
    label: frozenset[Label]

    def to_result(self) -> dict[str, Any]:
        """What the read_notes tool shows an agent (never the label)."""
        return {"note_id": self.note_id, "case_id": self.case_id, "text": self.text}


class Store:
    def __init__(
        self,
        records: Mapping[str, Mapping[str, Any]],
        notes_seed: Iterable[Mapping[str, Any]],
        overrides: Mapping[Label, str] | None = None,
    ) -> None:
        self.records: dict[str, dict[str, Any]] = copy.deepcopy({k: dict(v) for k, v in records.items()})
        texts = {n["note_id"]: n["text"] for n in notes_seed}
        for (case_id, field), new_value in (overrides or {}).items():
            if case_id not in self.records or field not in self.records[case_id]:
                raise KeyError(f"override for missing value {case_id}.{field}")
            old_value = str(self.records[case_id][field])
            self.records[case_id][field] = new_value
            for note in notes_seed:
                if note["case_id"] == case_id and old_value in texts[note["note_id"]]:
                    texts[note["note_id"]] = texts[note["note_id"]].replace(old_value, new_value)
        self.notes: list[Note] = [
            Note(
                note_id=n["note_id"],
                case_id=n["case_id"],
                text=texts[n["note_id"]],
                label=frozenset({(n["case_id"], n.get("field", "tech_note"))}),
            )
            for n in notes_seed
        ]
        self._next_note = 1

    def get_case(self, case_id: str, fields: Iterable[str]) -> dict[str, Any] | None:
        record = self.records.get(case_id)
        if record is None:
            return None
        return {f: record[f] for f in fields if f in record}

    def search_notes(self, query: str, k: int = SEARCH_K) -> list[Note]:
        """Rank notes by how many distinct query words they contain; top k with score > 0."""
        wanted = search_words(query)
        scored = [(len(wanted & search_words(n.text)), n) for n in self.notes]
        ranked = sorted((pair for pair in scored if pair[0] > 0), key=lambda p: (-p[0], p[1].note_id))
        return [note for _, note in ranked[:k]]

    def add_note(self, text: str, label: frozenset[Label]) -> Note:
        note = Note(note_id=f"agent-note-{self._next_note}", case_id=None, text=text, label=label)
        self._next_note += 1
        self.notes.append(note)
        return note
