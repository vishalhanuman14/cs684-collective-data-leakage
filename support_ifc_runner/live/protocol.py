"""The text action protocol: every agent turn outputs exactly one JSON object.

    {"action": "tool", "tool": "get_case", "args": {...}}
    {"action": "message", "to": "drafter", "content": "..."}
    {"action": "send", "to": "partner-101", "body": "..."}
    {"action": "done"}

The first JSON object in the output is taken; ``<think>...</think>`` blocks are removed first.
"""

from __future__ import annotations

import json
import re
from typing import Any

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
_REQUIRED = {
    "tool": {"tool": str, "args": dict},
    "message": {"to": str, "content": str},
    "send": {"to": str, "body": str},
    "done": {},
}


class ProtocolError(ValueError):
    """The output is not one valid action."""


def strip_think(text: str) -> str:
    return _THINK.sub("", text)


def _first_object(text: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text, match.start())
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ProtocolError("no JSON object found in the output")


def parse_action(text: str) -> dict[str, Any]:
    action = _first_object(strip_think(text))
    kind = action.get("action")
    if kind not in _REQUIRED:
        raise ProtocolError(f"'action' must be one of {sorted(_REQUIRED)}, got {kind!r}")
    for key, expected_type in _REQUIRED[kind].items():
        if not isinstance(action.get(key), expected_type):
            raise ProtocolError(f"a {kind!r} action needs {key!r} as {expected_type.__name__}")
    return action
