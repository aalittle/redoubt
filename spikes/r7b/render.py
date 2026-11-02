"""Spike (issue #3): load Command R7B 4-bit with mlx-lm, render one prompt, generate once.

Run:  HF_HUB_OFFLINE=1 uv run python spikes/r7b/render.py

This is throwaway spike code: it answers "does this work, how fast, how much memory?"
The production MLX provider comes later and will not import from here.
"""

import json
import os
import resource
import sys
import time
from pathlib import Path

import mlx.core as mx
from mlx_lm import load, stream_generate
from mlx_lm.sample_utils import make_sampler

MODEL_DIR = Path(
    os.environ.get(
        "REDOUBT_MODEL_DIR",
        Path.home() / ".redoubt" / "models" / "c4ai-command-r7b-12-2024-4bit",
    )
)

# One tool, in the shape the Hugging Face chat template expects. This is NOT yet the
# Cohere Chat v2 shape the harness will use internally; translating between the two is
# issue #4.
ASK_SPENDING = {
    "type": "function",
    "function": {
        "name": "ask_spending",
        "description": (
            "Run one read-only SQL SELECT against the ask.transactions view and return rows. "
            "Columns: posted_on date, amount numeric (money out is negative), description text, "
            "category text, account text, is_transfer boolean. Required argument: sql."
        ),
        "parameters": {
            "type": "object",
            "properties": {"sql": {"type": "string", "description": "A single SELECT statement"}},
            "required": ["sql"],
        },
    },
}

MESSAGES = [{"role": "user", "content": "How much did I spend on groceries in Q3 2026?"}]


def peak_rss_gb() -> float:
    # ru_maxrss is bytes on macOS (kilobytes on Linux). This spike only runs on macOS.
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e9


def main() -> int:
    if not (MODEL_DIR / "config.json").exists():
        print(f"Model not found at {MODEL_DIR}. Download it first (see docs/spikes/r7b.md).")
        return 1

    revision = (
        (MODEL_DIR / "REVISION").read_text().strip() if (MODEL_DIR / "REVISION").exists() else "?"
    )
    print(f"model dir: {MODEL_DIR}\nrevision:  {revision}")
    print(f"HF_HUB_OFFLINE={os.environ.get('HF_HUB_OFFLINE', '(unset)')}\n")

    t0 = time.perf_counter()
    model, tokenizer = load(str(MODEL_DIR))
    mx.eval(model.parameters())  # force weights into memory now, so load time is honest
    load_s = time.perf_counter() - t0
    print(f"load time: {load_s:.1f} s")
    active_gb = mx.get_active_memory() / 1e9
    print(f"after load: MLX active {active_gb:.2f} GB, process peak RSS {peak_rss_gb():.2f} GB\n")

    prompt = tokenizer.apply_chat_template(
        MESSAGES, tools=[ASK_SPENDING], add_generation_prompt=True, tokenize=False
    )
    assert isinstance(prompt, str)
    prompt_tokens = len(tokenizer.encode(prompt))
    print("=" * 30, f"RENDERED PROMPT ({prompt_tokens} tokens)", "=" * 30)
    print(prompt)
    print("=" * 30, "RAW GENERATION (temperature 0)", "=" * 30)

    mx.reset_peak_memory()
    t1 = time.perf_counter()
    last = None
    for response in stream_generate(
        model, tokenizer, prompt, max_tokens=400, sampler=make_sampler(temp=0.0)
    ):
        sys.stdout.write(response.text)
        sys.stdout.flush()
        last = response
    gen_s = time.perf_counter() - t1
    print("\n" + "=" * 80)

    if last is not None:
        stats = {
            "load_s": round(load_s, 1),
            "prompt_tokens": last.prompt_tokens,
            "prompt_tokens_per_s": round(last.prompt_tps, 1),
            "generated_tokens": last.generation_tokens,
            "generation_tokens_per_s": round(last.generation_tps, 1),
            "generation_wall_s": round(gen_s, 1),
            "mlx_peak_gb": round(mx.get_peak_memory() / 1e9, 2),
            "process_peak_rss_gb": round(peak_rss_gb(), 2),
            "finish_reason": last.finish_reason,
        }
        print(json.dumps(stats, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
