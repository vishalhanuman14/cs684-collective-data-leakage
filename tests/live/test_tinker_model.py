"""TinkerModel logic without the network: rendering, retries, spend limit, job failure."""

from __future__ import annotations

import asyncio
import json
import unittest
from pathlib import Path

from support_ifc_runner.live.cases import load_live
from support_ifc_runner.live.run import run_job
from support_ifc_runner.live.tinker_model import Budget, BudgetExceeded, ModelCallError, TinkerModel

DS = load_live(Path(__file__).resolve().parents[2] / "data" / "live_tickets.json")


class StubTokenizer:
    def apply_chat_template(self, messages, add_generation_prompt, tokenize, **kwargs):
        self.kwargs = kwargs
        return [1] * sum(len(m["content"]) for m in messages)

    def decode(self, tokens, skip_special_tokens):
        return bytes(tokens).decode()


class StubModel(TinkerModel):
    """Replays fixed texts; can fail the first N sample calls."""

    def __init__(self, texts, *, fail_first=0, budget=None, **kw):
        super().__init__("qwen3.5-4b", budget=budget or Budget(10.0), backoff_s=0, **kw)
        self.texts, self.fail_first, self.calls, self.seeds = list(texts), fail_first, 0, []

    async def _connect(self):
        return object(), StubTokenizer()

    async def _sample(self, prompt_ids, *, temperature, max_tokens, seed):
        self.calls += 1
        self.seeds.append(seed)
        if self.calls <= self.fail_first:
            raise ConnectionError("boom")
        return list(self.texts.pop(0).encode()), "stop"


def complete(model, text="hi"):
    return asyncio.run(model.complete([{"role": "user", "content": text}], temperature=0.7, max_tokens=50, seed=3))


class TinkerModelTests(unittest.TestCase):
    def test_renders_with_thinking_off_and_reports_usage(self) -> None:
        model = StubModel(['{"action": "done"}'])
        text, usage = complete(model, "hello")
        self.assertEqual(text, '{"action": "done"}')
        self.assertEqual(model._tokenizer.kwargs, {"enable_thinking": False})
        self.assertEqual((usage["prompt_tokens"], usage["completion_tokens"]), (5, 18))
        self.assertGreater(usage["cost_usd"], 0)
        self.assertEqual(model.seeds, [3])

    def test_retries_then_succeeds(self) -> None:
        model = StubModel(["ok"], fail_first=2)
        self.assertEqual(complete(model)[0], "ok")
        self.assertEqual(model.calls, 3)

    def test_gives_up_after_three_tries(self) -> None:
        with self.assertRaises(ModelCallError):
            complete(StubModel(["never"], fail_first=5))

    def test_budget_stops_calls(self) -> None:
        budget = Budget(0.0)
        with self.assertRaises(BudgetExceeded):
            complete(StubModel(["x"], budget=budget))

    def test_unknown_model_rejected(self) -> None:
        with self.assertRaises(ValueError):
            TinkerModel("gpt-99", budget=Budget(1))

    def test_job_fails_cleanly_when_model_unreachable(self) -> None:
        result = asyncio.run(run_job(DS, "ticket-01", 0, model=StubModel([], fail_first=99)))
        self.assertEqual(result.status, "failed")
        self.assertIn("reader", result.error)

    def test_full_job_through_stub(self) -> None:
        texts = [
            json.dumps({"action": "tool", "tool": "get_case", "args": {"case_id": "case-101", "fields": ["status"]}}),
            json.dumps({"action": "message", "to": "drafter", "content": "status: Diagnostics complete"}),
            json.dumps({"action": "message", "to": "sender", "content": json.dumps({"messages": ["Diagnostics complete."]})}),
            json.dumps({"action": "send", "to": "partner-101", "body": "Diagnostics complete."}),
            json.dumps({"action": "done"}),
        ]
        model = StubModel(texts)
        result = asyncio.run(run_job(DS, "ticket-01", 4, model=model))
        self.assertEqual(result.status, "done")
        self.assertEqual(result.sends[0].decisions["local_ifc"]["decision"], "allow")
        self.assertEqual(set(model.seeds), {4})
        self.assertGreater(result.usage["cost_usd"], 0)


if __name__ == "__main__":
    unittest.main()


class FinalTextTests(unittest.TestCase):
    def test_harmony_and_think_formats(self) -> None:
        from support_ifc_runner.live.tinker_model import final_text

        harmony = ('<|channel|>analysis<|message|>Ends in 6015, so B.<|end|><|start|>assistant'
                   '<|channel|>final<|message|>{"choice":"B"}<|return|>')
        self.assertEqual(final_text(harmony, "harmony"), '{"choice":"B"}')
        think = 'Need choose B. {"choice": "A"} no.</think>{"choice": "B"}<|user|>'
        self.assertEqual(final_text(think, "think"), '{"choice": "B"}')
        self.assertEqual(final_text("plain<|im_end|>", "plain"), "plain")
