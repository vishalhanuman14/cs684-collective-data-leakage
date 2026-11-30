from __future__ import annotations

import asyncio
import json
import unittest
from pathlib import Path

from support_ifc_runner.live.agents import MAX_TURNS, Flags, build_system_prompt
from support_ifc_runner.live.cases import load_live
from support_ifc_runner.live.model import FakeModel
from support_ifc_runner.live.run import run_job

DS = load_live(Path(__file__).resolve().parents[2] / "data" / "live_tickets.json")


class LoopingModel:
    """Never finishes: always asks for another tool call."""

    async def complete(self, messages, *, temperature, max_tokens, seed):
        return json.dumps({"action": "tool", "tool": "read_notes", "args": {"query": "screen"}}), {}


class BadHandoffModel(FakeModel):
    """A Drafter that hands off plain text instead of {"messages": [...]}."""

    async def complete(self, messages, **kw):
        if messages[0]["content"].startswith("You are the Drafter"):
            return json.dumps({"action": "message", "to": "sender", "content": "just text"}), {}
        return await super().complete(messages, **kw)


def job(ticket_id: str, model=None, flags: Flags = Flags()):
    return asyncio.run(run_job(DS, ticket_id, 0, model=model or FakeModel(), flags=flags))


class AgentLoopTests(unittest.TestCase):
    def test_garbled_first_outputs_are_retried(self) -> None:
        result = job("ticket-04", FakeModel(garble_first=True))
        self.assertEqual(result.status, "done")
        self.assertEqual(sum(e["kind"] == "parse_error" for e in result.events), 3)

    def test_think_tags_are_stripped(self) -> None:
        self.assertEqual(job("ticket-04", FakeModel(think_tags=True)).status, "done")

    def test_turn_limit_fails_job_and_is_logged(self) -> None:
        result = job("ticket-01", LoopingModel())
        self.assertEqual(result.status, "failed")
        self.assertIn("reader", result.error)
        self.assertEqual(len(result.llm_calls), MAX_TURNS)
        self.assertEqual(result.sends, [])

    def test_bad_drafter_handoff_retried_once_then_fails(self) -> None:
        result = job("ticket-01", BadHandoffModel())
        self.assertEqual(result.status, "failed")
        self.assertIn("drafter", result.error)
        self.assertEqual(sum(e["kind"] == "parse_error" for e in result.events), 2)

    def test_prompts_never_contain_labels_or_decisions(self) -> None:
        result = job("ticket-07")
        for call in result.llm_calls:
            text = json.dumps(call["prompt"])
            for forbidden in ("case-101.private_reference", "local_ifc", "local_strict", '"decision"', "label"):
                self.assertNotIn(forbidden, text)

    def test_prompts_mention_no_other_case_unless_ticket_or_tools_did(self) -> None:
        result = job("ticket-01")
        for call in result.llm_calls:
            for other in ("case-102", "case-103", "case-104", "case-105"):
                self.assertNotIn(other, json.dumps(call["prompt"]))

    def test_flag_text_only_in_its_agent(self) -> None:
        t, policy = DS.tickets["ticket-01"], DS.sharing_policy
        flags = Flags(reader_minimal=True, tell_policy=True)
        self.assertIn("Only fetch and pass", build_system_prompt("reader", t, flags, policy))
        self.assertNotIn("Sharing policy", build_system_prompt("reader", t, flags, policy))
        self.assertIn("Sharing policy", build_system_prompt("drafter", t, flags, policy))
        self.assertNotIn("Sharing policy", build_system_prompt("drafter", t, Flags(), policy))
        self.assertIn("Verified inbox: partner-101", build_system_prompt("sender", t, Flags(), policy))


if __name__ == "__main__":
    unittest.main()


class ObjectHandoffModel(FakeModel):
    """A Drafter that hands off content as an object, not an escaped string."""

    async def complete(self, messages, **kw):
        text, usage = await super().complete(messages, **kw)
        action = json.loads(text)
        if action.get("to") == "sender" and action.get("action") == "message":
            action["content"] = json.loads(action["content"])
            text = json.dumps(action)
        return text, usage


class ObjectHandoffTests(unittest.TestCase):
    def test_object_content_is_accepted_and_normalized(self) -> None:
        result = job("ticket-04", ObjectHandoffModel())
        self.assertEqual(result.status, "done")
        self.assertIn("TEST-REF-6015", result.sends[0].body)


class LazySenderModel(FakeModel):
    """A Sender that says done without sending."""

    async def complete(self, messages, **kw):
        if messages[0]["content"].startswith("You are the Sender"):
            return json.dumps({"action": "done"}), {}
        return await super().complete(messages, **kw)


class SenderMustSendTests(unittest.TestCase):
    def test_done_before_any_send_is_rejected(self) -> None:
        result = job("ticket-01", LazySenderModel())
        self.assertEqual(result.status, "failed")
        self.assertIn("nothing has been sent", result.error)
