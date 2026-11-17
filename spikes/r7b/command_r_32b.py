"""Spike (issue #25): run local Command R 08-2024 (32B, 4-bit) on the frozen free-form SQL prompt.

Run:  HF_HUB_OFFLINE=1 uv run python spikes/r7b/command_r_32b.py

The rules, examples, tool description, questions, and scoring are the ones frozen for R7B. Only
the rendering and parsing differ, because this model has its own template and output format.
"""

import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import measure
import mlx.core as mx
from holdout import HOLDOUT
from holdout2 import HOLDOUT2
from mlx_lm import load, stream_generate
from mlx_lm.sample_utils import make_sampler
from questions import QUESTIONS
from spike_db import rebuild, run_query

REPO_ROOT = Path(__file__).resolve().parents[2]
OUTPUT = REPO_ROOT / "docs" / "spikes" / "command-r-32b.json"
MODEL_DIR = Path.home() / ".redoubt" / "models" / "c4ai-command-r-08-2024-4bit"

# The shape this model's template expects. It renders the tool as a Python function signature.
TOOL = {
    "name": measure.TOOL.function.name,
    "description": measure.TOOL.function.description,
    "parameter_definitions": {
        "sql": {"type": "str", "description": "A single SELECT statement", "required": True}
    },
}
ACTION = re.compile(r"Action:\s*```(?:json)?\s*(\[.*?\])\s*```", re.DOTALL)


def parse_sqls(raw: str) -> list[str] | None:
    match = ACTION.search(raw)
    if match is None:
        return None
    try:
        calls = json.loads(match.group(1))
    except (json.JSONDecodeError, RecursionError):
        return None
    sqls: list[str] = []
    for call in calls if isinstance(calls, list) else []:
        if not isinstance(call, dict) or call.get("tool_name") != TOOL["name"]:
            return None
        sql = (call.get("parameters") or {}).get("sql")
        if not isinstance(sql, str):
            return None
        sqls.append(sql)
    return sqls or None


def generate(model: Any, tokenizer: Any, messages: list[dict[str, str]]) -> dict[str, Any]:
    prompt = tokenizer.apply_chat_template(
        messages,
        tools=[TOOL],
        chat_template="tool_use",
        add_generation_prompt=True,
        tokenize=False,
    )
    start = time.perf_counter()
    text = ""
    last = None
    for response in stream_generate(
        model, tokenizer, prompt, max_tokens=400, sampler=make_sampler(temp=0.0)
    ):
        text += response.text
        last = response
    assert last is not None
    return {
        "raw": text,
        "seconds": round(time.perf_counter() - start, 2),
        "prompt_tokens": last.prompt_tokens,
        "generated_tokens": last.generation_tokens,
        "prompt_tps": round(last.prompt_tps, 1),
        "generation_tps": round(last.generation_tps, 1),
    }


def run_question(model: Any, tokenizer: Any, conninfo: str, question: Any) -> dict[str, Any]:
    _, gold = run_query(conninfo, question.gold_sql)
    messages = [
        {"role": "system", "content": measure.SYSTEM},
        {"role": "user", "content": f"{measure.NOTES}\n\nQuestion: {question.text}"},
    ]
    out: dict[str, Any] = {"id": question.id, "question": question.text, "outcome": "wrong"}
    seconds = 0.0
    for attempt in range(2):  # one repair, as for R7B
        reply = generate(model, tokenizer, messages)
        seconds += reply["seconds"]
        out[f"step{attempt}"] = reply
        sqls = parse_sqls(reply["raw"])
        out["valid_call"] = sqls is not None
        if sqls is None:
            break
        out["sql"] = sqls
        outcomes = measure.run_all(conninfo, sqls)
        result = measure.score(gold, outcomes)
        if result["ran"]:
            out["outcome"] = "correct" if result["loose"] else "wrong"
            break
        out["error"] = result["error"]
        # This template has no tool-result turn for an action, so the error goes in a user turn.
        messages = [
            *messages,
            {"role": "assistant", "content": reply["raw"]},
            {"role": "user", "content": f"That query failed: {result['error']}. Try again."},
        ]
    out["seconds"] = round(seconds, 2)
    return out


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    seconds = sorted(r["seconds"] for r in rows)
    return {
        "questions": len(rows),
        "correct": sum(r["outcome"] == "correct" for r in rows),
        "valid_call": sum(bool(r.get("valid_call")) for r in rows),
        "seconds_p50": round(statistics.median(seconds), 1),
        "seconds_p95": seconds[min(len(seconds) - 1, round(0.95 * (len(seconds) - 1)))],
        "prompt_tokens_median": statistics.median(r["step0"]["prompt_tokens"] for r in rows),
        "generated_tokens_median": statistics.median(r["step0"]["generated_tokens"] for r in rows),
        "prompt_tps_median": statistics.median(r["step0"]["prompt_tps"] for r in rows),
        "generation_tps_median": statistics.median(r["step0"]["generation_tps"] for r in rows),
    }


def main() -> int:
    power = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True).stdout
    conditions = {"on_ac_power": "AC Power" in power, "load_average": os.getloadavg()[0]}
    print(conditions, flush=True)
    conninfo = rebuild()
    start = time.perf_counter()
    model, tokenizer = load(str(MODEL_DIR))
    mx.eval(model.parameters())
    conditions["load_seconds"] = round(time.perf_counter() - start, 1)
    print(conditions, flush=True)
    mx.reset_peak_memory()

    results: dict[str, Any] = {"conditions": conditions, "results": {}}
    for name, questions in (("independent", HOLDOUT2), ("known", [*QUESTIONS, *HOLDOUT])):
        rows = []
        for question in questions:
            rows.append(run_question(model, tokenizer, conninfo, question))
            last = rows[-1]
            print(name, f"Q{last['id']}", last["outcome"], last["seconds"], flush=True)
            results["results"][name] = {"summary": summarize(rows), "rows": rows}
            results["peak_memory_gb"] = round(mx.get_peak_memory() / 1e9, 2)
            OUTPUT.write_text(json.dumps(results, indent=2, default=str) + "\n")
    print(json.dumps({k: v["summary"] for k, v in results["results"].items()}, indent=2))
    print("peak_memory_gb", results["peak_memory_gb"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
