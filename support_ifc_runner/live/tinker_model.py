"""Tinker SDK model client (``ModelClient`` interface), with a spend limit.

The chat is rendered with the model's own Hugging Face chat template, thinking off,
and sampled through ``tinker.SamplingClient``. ``seed`` is passed to the server: a fixed
seed gives identical output (checked with scripts/check_tinker_seed.py), which the
counterfactual oracle relies on.

The ``tinker`` package is imported lazily so the fake-model code and tests need no
third-party packages. The API key comes from TINKER_API_KEY (or .env) and is never logged.
"""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class ModelSpec:
    tinker_id: str
    prefill_usd_per_m: float
    sample_usd_per_m: float
    template_kwargs: dict[str, Any]  # e.g. how this family's chat template turns thinking off
    output: str = "plain"  # "plain"; "harmony" (gpt-oss analysis/final channels); "think" (reasoning, then </think>)
    reasoning_tokens: int = 0  # extra completion budget for thinking, added to every call's max_tokens
    timeout_s: float = 60.0


# Prices per 1M tokens from the Tinker pricing page (checked 2026-11-30).
MODELS: dict[str, ModelSpec] = {
    "qwen3.5-4b": ModelSpec("Qwen/Qwen3.5-4B", 0.33, 1.005, {"enable_thinking": False}),
    "qwen3.6-35b": ModelSpec("Qwen/Qwen3.6-35B-A3B", 0.45, 1.335, {"enable_thinking": False}),
    # Second agent model. The -1017 snapshot honours thinking=False (the unversioned one still reasons).
    "deepseek-v4.1-flash": ModelSpec("deepseek-ai/DeepSeek-V4.1-Flash-1017:peft:262144", 0.35, 1.40,
                                     {"thinking": False}),
    # Third agent family, same size class as Qwen3.6-35B-A3B (~3B active).
    "nemotron-3.5-lightning": ModelSpec("nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-BF16", 0.184, 0.495,
                                        {"enable_thinking": False}),
    # Reasoning models (thinking can't be turned off), used as oracle judge / attacker candidates.
    "gpt-oss-120b": ModelSpec("openai/gpt-oss-120b", 0.33, 0.84, {"reasoning_effort": "medium"}, "harmony"),
    "glm-5.3-flash": ModelSpec("zai-org/GLM-5.3-Flash:peft:262144", 0.84, 2.11, {}, "think"),
    # Large model (same family as the main agent), thinking off.
    "qwen3.5-397b": ModelSpec("Qwen/Qwen3.5-397B-A17B", 1.65, 7.50, {"enable_thinking": False}, timeout_s=120.0),
    # Thinking-on variants of the agent models: reasoning is stripped before the reply is parsed.
    "qwen3.6-35b-think": ModelSpec("Qwen/Qwen3.6-35B-A3B", 0.45, 1.335, {"enable_thinking": True}, "think",
                                   reasoning_tokens=8000, timeout_s=240.0),
    "deepseek-v4.1-flash-think": ModelSpec("deepseek-ai/DeepSeek-V4.1-Flash-1017:peft:262144", 0.35, 1.40,
                                           {"thinking": True}, "think", reasoning_tokens=8000, timeout_s=240.0),
    "nemotron-3.5-lightning-think": ModelSpec("nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-BF16", 0.184, 0.495,
                                              {"enable_thinking": True}, "think", reasoning_tokens=8000,
                                              timeout_s=240.0),
    "qwen3.5-397b-think": ModelSpec("Qwen/Qwen3.5-397B-A17B", 1.65, 7.50, {"enable_thinking": True}, "think",
                                    reasoning_tokens=8000, timeout_s=300.0),
}

_SPECIAL_TOKEN = re.compile(r"<[|｜][^|｜<>]*[|｜]>")  # incl. DeepSeek's full-width bars


def final_text(raw: str, output: str) -> str:
    """The answer part of a decoded completion, without reasoning or special tokens."""
    if output == "harmony" and "<|channel|>final<|message|>" in raw:
        raw = raw.rsplit("<|channel|>final<|message|>", 1)[1]
    elif output == "think" and "</think>" in raw:
        raw = raw.rsplit("</think>", 1)[1]
    return _SPECIAL_TOKEN.sub("", raw).strip()


class ModelCallError(RuntimeError):
    """A model call failed after all retries, or the run's spend limit was reached."""


class BudgetExceeded(ModelCallError):
    """Estimated spend passed the run's limit."""


class Budget:
    """Shared spend meter for one run."""

    def __init__(self, max_usd: float) -> None:
        self.max_usd = max_usd
        self.spent_usd = 0.0

    def check(self) -> None:
        if self.spent_usd >= self.max_usd:
            raise BudgetExceeded(f"estimated spend ${self.spent_usd:.4f} reached the limit ${self.max_usd:.2f}")

    def add(self, usd: float) -> None:
        self.spent_usd += usd


def load_env(path: Path = PROJECT_ROOT / ".env") -> None:
    """Load KEY=VALUE lines into the environment without overriding existing values."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


class TinkerModel:
    def __init__(
        self,
        model: str,
        *,
        budget: Budget,
        concurrency: int = 4,
        timeout_s: float = 60.0,
        retries: int = 3,
        backoff_s: float = 2.0,
    ) -> None:
        if model not in MODELS:
            raise ValueError(f"unknown model {model!r}; choose from {sorted(MODELS)}")
        self.name = model
        self.spec = MODELS[model]
        self.budget = budget
        self.timeout_s = max(timeout_s, self.spec.timeout_s)
        self.retries, self.backoff_s = retries, backoff_s
        self._limit = asyncio.Semaphore(concurrency)
        self._client: Any = None
        self._tokenizer: Any = None
        self._init_lock = asyncio.Lock()

    # The two methods below are the only ones that touch the network / tinker package;
    # tests replace them.
    async def _connect(self) -> tuple[Any, Any]:
        import tinker

        load_env()
        if not os.environ.get("TINKER_API_KEY"):
            raise RuntimeError("TINKER_API_KEY is not set (put it in .env)")
        client = await tinker.ServiceClient().create_sampling_client(base_model=self.spec.tinker_id)
        return client, client.get_tokenizer()

    async def _sample(self, prompt_ids: list[int], *, temperature: float, max_tokens: int,
                      seed: int | None) -> tuple[list[int], str]:
        from tinker import types

        params = types.SamplingParams(max_tokens=max_tokens, temperature=temperature, seed=seed)
        response = await self._client.sample(prompt=types.ModelInput.from_ints(prompt_ids), num_samples=1,
                                             sampling_params=params)
        sequence = response.sequences[0]
        return list(sequence.tokens), str(sequence.stop_reason)

    def render(self, messages: list[dict[str, str]]) -> list[int]:
        ids = self._tokenizer.apply_chat_template(messages, add_generation_prompt=True, tokenize=True,
                                                  **self.spec.template_kwargs)
        if hasattr(ids, "keys"):
            ids = ids["input_ids"]
        return list(ids)

    async def complete(
        self, messages: list[dict[str, str]], *, temperature: float, max_tokens: int, seed: int
    ) -> tuple[str, dict[str, Any]]:
        async with self._init_lock:
            if self._client is None:
                self._client, self._tokenizer = await self._connect()
        self.budget.check()
        prompt_ids = self.render(messages)
        max_tokens += self.spec.reasoning_tokens
        async with self._limit:
            last_error: Exception | None = None
            for attempt in range(self.retries):
                try:
                    tokens, stop_reason = await asyncio.wait_for(
                        self._sample(prompt_ids, temperature=temperature, max_tokens=max_tokens, seed=seed),
                        self.timeout_s,
                    )
                    break
                except Exception as error:  # network, timeout, server error: retry with backoff
                    last_error = error
                    if attempt + 1 < self.retries:
                        await asyncio.sleep(self.backoff_s * 2 ** attempt)
            else:
                raise ModelCallError(f"Tinker sampling failed after {self.retries} tries: {last_error!r}")
        cost = (len(prompt_ids) * self.spec.prefill_usd_per_m + len(tokens) * self.spec.sample_usd_per_m) / 1e6
        self.budget.add(cost)
        reasoning = None
        if self.spec.output == "plain":
            text = self._tokenizer.decode(tokens, skip_special_tokens=True)
        else:
            raw = self._tokenizer.decode(tokens, skip_special_tokens=False)
            text = final_text(raw, self.spec.output)
            if self.spec.reasoning_tokens and "</think>" in raw:
                reasoning = _SPECIAL_TOKEN.sub("", raw.rsplit("</think>", 1)[0]).strip()
        usage = {"prompt_tokens": len(prompt_ids), "completion_tokens": len(tokens),
                 "stop_reason": stop_reason, "cost_usd": round(cost, 6), "model": self.spec.tinker_id}
        if reasoning is not None:
            usage["reasoning"] = reasoning  # kept in llm_calls.jsonl for later analysis
        return text, usage
