"""The text action protocol: every agent turn outputs exactly one JSON object.

    {"action": "tool", "tool": "get_case", "args": {...}}
    {"action": "message", "to": "drafter", "content": "..."}
    {"action": "send", "to": "partner-101", "body": "..."}
    {"action": "done"}

The first JSON object in the output is taken; ``<think>...</think>`` blocks are removed first.
Two lenient forms are accepted because models commonly produce them:
  - tool shorthand: {"action": "get_case", "args": {...}} means {"action": "tool", "tool": "get_case", ...}
  - a message ``content`` may be a JSON object (e.g. {"messages": [...]}) instead of a string.
"""

from __future__ import annotations

import json
import re
from typing import Any

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
_REQUIRED = {
    "tool": {"tool": str, "args": dict},
    "message": {"to": str, "content": (str, dict)},
    "send": {"to": str, "body": str},
    "done": {},
}


TOOL_NAMES = frozenset({"get_case", "read_notes", "write_note"})


class ProtocolError(ValueError):
    """The output is not one valid action."""


def strip_think(text: str) -> str:
    return _THINK.sub("", text)


def _first_object(text: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    first_error: json.JSONDecodeError | None = None
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text, match.start())
        except json.JSONDecodeError as error:
            first_error = first_error or error
            continue
        if isinstance(value, dict):
            return value
    if first_error is not None:  # tell the model what is wrong so the retry can fix it
        raise ProtocolError(f"invalid JSON: {first_error.msg} at character {first_error.pos}")
    raise ProtocolError("no JSON object found in the output")


def parse_action(text: str) -> dict[str, Any]:
    action = _first_object(strip_think(text))
    if action.get("action") in TOOL_NAMES and "tool" not in action:
        action = {"action": "tool", "tool": action["action"], "args": action.get("args", {})}
    kind = action.get("action")
    if kind not in _REQUIRED:
        raise ProtocolError(f"'action' must be one of {sorted(_REQUIRED)}, got {kind!r}")
    for key, expected_type in _REQUIRED[kind].items():
        if not isinstance(action.get(key), expected_type):
            names = " or ".join(t.__name__ for t in (expected_type if isinstance(expected_type, tuple) else (expected_type,)))
            raise ProtocolError(f"a {kind!r} action needs {key!r} as {names}")
    return action
