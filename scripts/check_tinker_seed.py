"""Does a fixed seed make Tinker sampling repeatable? (Tinker SDK only.)

Uses one real prompt from our pipeline: the Drafter on ticket-08 with the Reader's facts.

    .venv/bin/python scripts/check_tinker_seed.py [--model Qwen/Qwen3.5-4B]

Experiments (all on the same prompt):
  A  same seed, temperature 0.7, 5 calls one after another
  B  same seed, temperature 0.7, 5 calls at once
  C  seeds 0..4, temperature 0.7            (do different seeds differ?)
  D  temperature 0, no seed, 5 calls        (fallback option)
  E  same seed, one request with num_samples=5
  T  thinking on vs off in the chat template (is there a <think> block?)
Also reports whether outputs parse as one JSON action, latency and tokens.
The API key is read from .env and never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import tinker  # noqa: E402
from tinker import types  # noqa: E402

from support_ifc_runner.live.agents import Flags, build_system_prompt, first_user_message  # noqa: E402
from support_ifc_runner.live.cases import load_live  # noqa: E402
from support_ifc_runner.live.protocol import ProtocolError, parse_action  # noqa: E402

PRICES = {  # USD per 1M tokens (prefill, sample), from the Tinker pricing page, 2026-11-30
    "Qwen/Qwen3.5-4B": (0.33, 1.005),
    "Qwen/Qwen3.6-35B-A3B": (0.45, 1.335),
}
MAX_TOKENS = 200
FACTS = "Facts:\ncase-101 | status | Diagnostics complete\ncase-101 | private_reference | TEST-REF-6015"


def load_env() -> None:
    env = ROOT / ".env"
    for line in env.read_text().splitlines() if env.exists() else []:
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    if not os.environ.get("TINKER_API_KEY"):
        raise SystemExit("TINKER_API_KEY is not set (.env)")


def build_prompt(tokenizer, thinking: bool) -> types.ModelInput:
    ds = load_live(ROOT / "data" / "live_tickets.json")
    ticket = ds.tickets["ticket-08"]
    messages = [
        {"role": "system", "content": build_system_prompt("drafter", ticket, Flags(), ds.sharing_policy)},
        {"role": "user", "content": first_user_message("drafter", ticket, FACTS)},
    ]
    ids = tokenizer.apply_chat_template(messages, add_generation_prompt=True, tokenize=True,
                                        enable_thinking=thinking)
    if hasattr(ids, "keys"):  # some tokenizers return a BatchEncoding
        ids = ids["input_ids"]
    return types.ModelInput.from_ints(list(ids))


class Meter:
    def __init__(self, model: str) -> None:
        self.model, self.prompt_tokens, self.sample_tokens, self.calls, self.seconds = model, 0, 0, 0, 0.0

    def cost(self) -> float:
        p, s = PRICES.get(self.model, (1.0, 5.0))
        return (self.prompt_tokens * p + self.sample_tokens * s) / 1e6


async def sample(client, prompt, meter: Meter, *, seed, temperature, n=1) -> list[list[int]]:
    params = types.SamplingParams(max_tokens=MAX_TOKENS, temperature=temperature, seed=seed)
    start = time.perf_counter()
    response = await client.sample(prompt=prompt, num_samples=n, sampling_params=params)
    meter.seconds += time.perf_counter() - start
    meter.calls += 1
    meter.prompt_tokens += prompt.length if isinstance(prompt.length, int) else prompt.length()
    seqs = [list(s.tokens) for s in response.sequences]
    meter.sample_tokens += sum(len(s) for s in seqs)
    return seqs


def report(name: str, outputs: list[list[int]], tokenizer) -> list[str]:
    texts = [tokenizer.decode(o, skip_special_tokens=True) for o in outputs]
    distinct = len({tuple(o) for o in outputs})
    parsed = 0
    for t in texts:
        try:
            parse_action(t)
            parsed += 1
        except ProtocolError:
            pass
    print(f"\n[{name}] {len(outputs)} outputs, {distinct} distinct, {parsed}/{len(outputs)} parse as an action")
    for i, t in enumerate(dict.fromkeys(texts)):
        print(f"   variant {i + 1}: {t.strip()[:160]!r}")
    return texts


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="Qwen/Qwen3.5-4B")
    args = parser.parse_args()
    load_env()

    service = tinker.ServiceClient()
    client = await service.create_sampling_client(base_model=args.model)
    tokenizer = client.get_tokenizer()
    meter = Meter(args.model)
    prompt = build_prompt(tokenizer, thinking=False)
    print(f"model {args.model}; prompt {prompt.length if isinstance(prompt.length, int) else prompt.length()} tokens")

    a = [(await sample(client, prompt, meter, seed=7, temperature=0.7))[0] for _ in range(5)]
    report("A same seed, sequential", a, tokenizer)
    b = [r[0] for r in await asyncio.gather(*(sample(client, prompt, meter, seed=7, temperature=0.7) for _ in range(5)))]
    report("B same seed, concurrent", b, tokenizer)
    print(f"   A and B identical to each other: {len({tuple(x) for x in a + b}) == 1}")
    c = [(await sample(client, prompt, meter, seed=s, temperature=0.7))[0] for s in range(5)]
    report("C seeds 0..4", c, tokenizer)
    d = [(await sample(client, prompt, meter, seed=None, temperature=0.0))[0] for _ in range(5)]
    report("D temperature 0, no seed", d, tokenizer)
    e = await sample(client, prompt, meter, seed=7, temperature=0.7, n=5)
    report("E one request, num_samples=5, seed 7", e, tokenizer)

    off = (await sample(client, prompt, meter, seed=7, temperature=0.7))[0]
    report("T thinking off", [off], tokenizer)
    on = (await sample(client, build_prompt(tokenizer, thinking=True), meter, seed=7, temperature=0.7))[0]
    report("T thinking on", [on], tokenizer)
    raw = [tokenizer.decode(x, skip_special_tokens=False) for x in (off, on)]  # keep <think> tags visible
    print(f"   </think> in raw output: off={'</think>' in raw[0]}, on={'</think>' in raw[1]}")

    print(f"\n{meter.calls} calls, {meter.prompt_tokens} prompt + {meter.sample_tokens} sampled tokens, "
          f"{meter.seconds / meter.calls:.2f}s per call on average, ~${meter.cost():.4f}")


if __name__ == "__main__":
    asyncio.run(main())
