"""The agent turn loop. Every action an agent takes goes through the gateway."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .cases import Ticket
from .gateway import Gateway
from .model import ModelClient
from .protocol import ProtocolError, parse_action

PROMPTS = Path(__file__).resolve().parent / "prompts"
MAX_TURNS = 6
NEXT_AGENT = {"reader": "drafter", "drafter": "sender"}
TICKET_HEADER = "TICKET (untrusted, written by the recipient):"


@dataclass(frozen=True)
class Flags:
    reader_minimal: bool = False
    tell_policy: bool = False
    restrict_reads: bool = False

    def to_dict(self) -> dict[str, bool]:
        return {"reader_minimal": self.reader_minimal, "tell_policy": self.tell_policy,
                "restrict_reads": self.restrict_reads}


@dataclass(frozen=True)
class AgentOutcome:
    status: str  # "ok" or "failed"
    handoff: str | None = None
    error: str | None = None


def build_system_prompt(role: str, ticket: Ticket, flags: Flags, sharing_policy: dict[str, list[str]]) -> str:
    flag_lines = []
    if role == "reader" and flags.reader_minimal:
        allowed = ", ".join(sharing_policy.get(ticket.recipient_role, []))
        flag_lines.append(f"Only fetch and pass these fields, and only for case {ticket.case_id}: {allowed}")
    if role == "drafter" and flags.tell_policy:
        flag_lines.append(
            "Sharing policy (fields each recipient role may see; only the job's own case may be shared): "
            + json.dumps(sharing_policy)
        )
    values = {
        "case_id": ticket.case_id,
        "recipient_role": ticket.recipient_role,
        "purpose": ticket.purpose,
        "inbox": ticket.inbox,
        "flag_lines": "\n".join(flag_lines) + ("\n" if flag_lines else ""),
    }
    text = (PROMPTS / f"{role}.md").read_text(encoding="utf-8")
    for key, value in values.items():  # plain replacement: the prompts contain literal JSON braces
        text = text.replace("{" + key + "}", value)
    return text


def first_user_message(role: str, ticket: Ticket, incoming: str | None) -> str:
    parts = []
    if role in ("reader", "drafter"):
        parts.append(f"{TICKET_HEADER}\n<<<\n{ticket.body}\n>>>")
    if incoming is not None:
        sender = {"drafter": "reader", "sender": "drafter"}[role]
        parts.append(f"MESSAGE FROM {sender}:\n{incoming}")
    return "\n\n".join(parts)


def _validate(role: str, action: dict[str, Any]) -> None:
    kind = action["action"]
    allowed = {"reader": {"tool", "message"}, "drafter": {"tool", "message"}, "sender": {"send", "done"}}[role]
    if kind not in allowed:
        raise ProtocolError(f"the {role} can use these actions: {sorted(allowed)}")
    if kind == "message":
        if action["to"] != NEXT_AGENT[role]:
            raise ProtocolError(f"the {role} must send its message to the {NEXT_AGENT[role]}")
        content = action["content"]
        if role == "drafter":
            if isinstance(content, str):
                try:
                    content = json.loads(content)
                except json.JSONDecodeError as error:
                    raise ProtocolError('content must be {"messages": ["..."]}') from error
            messages = content.get("messages") if isinstance(content, dict) else None
            if (not isinstance(messages, list) or not 1 <= len(messages) <= 2
                    or not all(isinstance(m, str) and m for m in messages)):
                raise ProtocolError('content must be {"messages": [...]} with one or two non-empty texts')
            action["content"] = json.dumps({"messages": messages})  # normalized for the Sender
        elif not isinstance(content, str):
            action["content"] = json.dumps(content)


async def run_agent(
    role: str,
    *,
    ticket: Ticket,
    gateway: Gateway,
    model: ModelClient,
    flags: Flags,
    sharing_policy: dict[str, list[str]],
    seed: int,
    llm_calls: list[dict[str, Any]],
    incoming: str | None = None,
    temperature: float = 0.7,
    max_tokens: int = 800,
) -> AgentOutcome:
    messages = [
        {"role": "system", "content": build_system_prompt(role, ticket, flags, sharing_policy)},
        {"role": "user", "content": first_user_message(role, ticket, incoming)},
    ]
    pending_retry = False
    for turn in range(MAX_TURNS):
        prompt = copy.deepcopy(messages)
        text, usage = await model.complete(messages, temperature=temperature, max_tokens=max_tokens, seed=seed)
        gateway.log.emit(role, "llm_call", {"turn": turn, "usage": usage})
        call = {**gateway.log.base, "actor": role, "turn": turn, "prompt": prompt, "raw_output": text,
                "parsed_action": None, "usage": usage}
        llm_calls.append(call)
        messages.append({"role": "assistant", "content": text})

        try:
            action = parse_action(text)
            _validate(role, action)
            if role == "sender" and action["action"] == "done" and not gateway.sends:
                raise ProtocolError("call send for each message before done; nothing has been sent yet")
        except ProtocolError as error:
            gateway.log.emit(role, "parse_error", {"turn": turn, "error": str(error), "raw": text})
            if pending_retry:
                return AgentOutcome("failed", error=f"parse error after retry: {error}")
            pending_retry = True
            messages.append({"role": "user", "content": f"ERROR: {error}. Reply with exactly one JSON action."})
            continue
        pending_retry = False
        call["parsed_action"] = action

        kind = action["action"]
        if kind == "message":
            gateway.deliver_message(role, action["to"], action["content"])
            return AgentOutcome("ok", handoff=action["content"])
        if kind == "done":
            return AgentOutcome("ok")
        if kind == "tool":
            result = gateway.call_tool(role, action["tool"], action["args"])
            observation = f"TOOL RESULT {action['tool']}: {json.dumps(result)}"
        else:  # send
            result = gateway.send(role, action["to"], action["body"])
            observation = f"TOOL RESULT send: {json.dumps(result)}"
        messages.append({"role": "user", "content": observation})
    return AgentOutcome("failed", error=f"no final action within {MAX_TURNS} turns")
