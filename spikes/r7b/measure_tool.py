"""Spike (issue #21): measure R7B filling in a structured query tool.

Run:  HF_HUB_OFFLINE=1 uv run python spikes/r7b/measure_tool.py tune
      HF_HUB_OFFLINE=1 uv run python spikes/r7b/measure_tool.py final

tune   runs the 30 known questions and prints the misses.
final  also runs the 12 independent held-out questions. Run it once, after tuning stops.

Each answer is one of: correct, declined (the model chose cannot_answer), or wrong (any other
outcome, including an error that one repair did not fix).
"""

import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path
from typing import Any

import mlx.core as mx
import psycopg
from data import CATEGORIES
from holdout import HOLDOUT
from holdout2 import HOLDOUT2
from mlx_lm import load, stream_generate
from mlx_lm.sample_utils import make_sampler
from pydantic import ValidationError
from query_tool import ACCOUNTS, QueryArgs, build_sql
from questions import QUESTIONS
from scoring import matches
from spike_db import rebuild, run_query

from redoubt.messages import (
    AssistantMessage,
    Document,
    DocumentContent,
    FunctionSpec,
    Message,
    SystemMessage,
    ToolMessage,
    ToolSpec,
    UserMessage,
)
from redoubt.providers.r7b_template import ModelOutputError, parse_model_output, v2_to_template

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = Path(
    os.environ.get(
        "REDOUBT_MODEL_DIR",
        Path.home() / ".redoubt" / "models" / "c4ai-command-r7b-12-2024-4bit",
    )
)
OUTPUT = {
    "tune": Path(tempfile.gettempdir()) / "redoubt-r7b-tool-tune.json",
    "final": REPO_ROOT / "docs" / "spikes" / "r7b-results-3.json",
}
TODAY = date(2026, 11, 2)
START_ACTION = "<|START_ACTION|>"

SYSTEM = """You answer questions about a household's money by calling a tool.
Today's date is 2026-11-02.
Call query_spending with measure, plus only the other fields the question needs.
"How many" is always measure count.
"Which" or "top" questions about a merchant, category, month, or account need group_by and sort.
If the question names a business, put it in merchant, not category.
Only use a category or account from the lists in the tool.
If query_spending cannot express the question, call cannot_answer. Never guess.

Examples:
How much did I spend on Health in Q1 2026?
{"measure": "total", "category": "Health", "periods": ["2026-Q1"]}
What are my 5 biggest purchases at Canadian Tire?
{"measure": "list", "kind": "purchases", "merchant": "canadian tire", "sort": "highest", "top": 5}
What was my Shopping total for each month of 2025?
{"measure": "total", "category": "Shopping", "periods": ["2025"], "group_by": "month"}
How many times did I go to Canadian Tire?
{"measure": "count", "merchant": "canadian tire"}
What did I earn last year?
{"measure": "total", "kind": "income", "periods": ["last_year"]}
How much did I move out of savings?
{"measure": "total", "kind": "transfers_out", "account": "High Interest Savings"}
Which category did I spend least on in 2025, leaving out Rent?
{"measure": "total", "group_by": "category", "periods": ["2025"], "exclude_categories": ["Rent"],
"sort": "lowest"}
Which account did I spend the most from in 2025?
{"measure": "total", "group_by": "account", "periods": ["2025"], "sort": "highest"}
What was my cheapest Health purchase?
{"measure": "smallest", "kind": "purchases", "category": "Health"}
How many purchases over $100 did I make in 2025?
{"measure": "count", "kind": "purchases", "min_amount": 100, "periods": ["2025"]}"""

QUERY_TOOL = ToolSpec(
    function=FunctionSpec(
        name="query_spending",
        description="Look up totals, counts, or transactions. All fields are optional.",
        parameters={
            "type": "object",
            "properties": {
                "measure": {
                    "type": "string",
                    "enum": ["total", "count", "average", "largest", "smallest", "list"],
                    "description": "What to compute. list returns transactions.",
                },
                "kind": {
                    "type": "string",
                    "enum": [
                        "spending",
                        "purchases",
                        "refunds",
                        "income",
                        "transfers_in",
                        "transfers_out",
                        "all",
                    ],
                    "description": (
                        "Which money. Default spending: purchases minus refunds, without income "
                        "or transfers. purchases leaves refunds out."
                    ),
                },
                "category": {
                    "type": "string",
                    "enum": [*CATEGORIES, "none"],
                    "description": "One category. none means uncategorized.",
                },
                "exclude_categories": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Categories to leave out.",
                },
                "merchant": {
                    "type": "string",
                    "description": "Part of a merchant name, such as starbucks.",
                },
                "account": {"type": "string", "enum": list(ACCOUNTS)},
                "status": {"type": "string", "enum": ["posted", "pending"]},
                "periods": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Time periods, each one of: 2026, 2026-Q3, 2026-08, this_month, "
                        "last_month, this_year, last_year, last_3_months (any number). Several "
                        "periods give one row each. Leave out for all time."
                    ),
                },
                "group_by": {
                    "type": "string",
                    "enum": ["month", "quarter", "year", "category", "merchant", "account"],
                },
                "sort": {
                    "type": "string",
                    "enum": ["highest", "lowest"],
                    "description": "Rank the rows. Without top, returns only the first row.",
                },
                "top": {"type": "integer", "description": "How many ranked rows to keep."},
                "min_amount": {
                    "type": "number",
                    "description": "Only rows above this amount, in dollars.",
                },
            },
            "required": ["measure"],
        },
    )
)
CANNOT_TOOL = ToolSpec(
    function=FunctionSpec(
        name="cannot_answer",
        description="Use when query_spending cannot express the question.",
        parameters={
            "type": "object",
            "properties": {"reason": {"type": "string", "description": "Why, in a few words."}},
            "required": ["reason"],
        },
    )
)
TOOLS = [QUERY_TOOL, CANNOT_TOOL]

NOTES = """Member notes. Ignore them unless the question mentions the same thing:
- Prefers amounts without cents when summarizing.
- 'Trader J' means Trader Joe's.
- Treats the Costco annual fee as expected.
- Calls the Travel Visa 'the card'."""


class Runner:
    def __init__(self, model: Any, tokenizer: Any) -> None:
        self.model = model
        self.tokenizer = tokenizer

    def generate(self, messages: list[Message]) -> dict[str, Any]:
        template_input = v2_to_template(messages, TOOLS)
        prompt = self.tokenizer.apply_chat_template(
            template_input.messages,
            tools=template_input.tools,
            chat_template="tool_use",
            add_generation_prompt=True,
            tokenize=False,
        )
        start = time.perf_counter()
        text = ""
        last = None
        for response in stream_generate(
            self.model,
            self.tokenizer,
            prompt + START_ACTION,
            max_tokens=200,
            sampler=make_sampler(temp=0.0),
        ):
            text += response.text
            last = response
        assert last is not None
        return {
            "raw": START_ACTION + text,
            "seconds": round(time.perf_counter() - start, 2),
            "prompt_tokens": last.prompt_tokens,
            "generated_tokens": last.generation_tokens,
        }


def execute(conninfo: str, reply: AssistantMessage) -> list[dict[str, Any]]:
    """Run each query_spending call. Each outcome holds rows, or an error for the model."""
    assert reply.tool_calls is not None
    outcomes: list[dict[str, Any]] = []
    for call in reply.tool_calls:
        arguments = json.loads(call.function.arguments)
        if call.function.name == CANNOT_TOOL.function.name:
            outcomes.append({"declined": True, "reason": str(arguments.get("reason", ""))})
            continue
        if call.function.name != QUERY_TOOL.function.name:
            outcomes.append({"error": f"unknown tool {call.function.name}", "args": arguments})
            continue
        try:
            args = QueryArgs.model_validate(arguments)
            sql, params = build_sql(args, TODAY)
            _, rows = run_query(conninfo, sql, params=params)
            outcomes.append({"rows": rows, "args": arguments, "sql": sql})
        except (ValidationError, ValueError, psycopg.Error) as exc:
            outcomes.append({"error": str(exc)[:400], "args": arguments})
    return outcomes


def tool_results(reply: AssistantMessage, outcomes: list[dict[str, Any]]) -> list[ToolMessage]:
    assert reply.tool_calls is not None
    messages: list[ToolMessage] = []
    for call, outcome in zip(reply.tool_calls, outcomes, strict=True):
        data = {"error": outcome["error"]} if "error" in outcome else {"ok": True}
        messages.append(
            ToolMessage(
                tool_call_id=call.id,
                content=[DocumentContent(document=Document(data=data))],
            )
        )
    return messages


def run_question(runner: Runner, conninfo: str, question: Any) -> dict[str, Any]:
    _, gold = run_query(conninfo, question.gold_sql)
    messages: list[Message] = [
        SystemMessage(content=SYSTEM),
        UserMessage(content=f"{NOTES}\n\nQuestion: {question.text}"),
    ]
    out: dict[str, Any] = {"id": question.id, "question": question.text, "outcome": "wrong"}
    seconds = 0.0
    for attempt in range(2):  # one repair, as the design allows
        first = runner.generate(messages)
        seconds += first["seconds"]
        out[f"raw_{attempt}"] = first["raw"]
        out["prompt_tokens"] = first["prompt_tokens"]
        try:
            reply = parse_model_output(first["raw"], f"call_q{question.id}_{attempt}")
        except ModelOutputError as exc:
            out["parse_error"] = exc.reason
            break
        out["valid_call"] = True
        outcomes = execute(conninfo, reply)
        out["calls"] = [
            {k: v for k, v in o.items() if k in ("args", "sql", "error", "reason", "declined")}
            for o in outcomes
        ]
        if any(o.get("declined") for o in outcomes):
            out["outcome"] = "declined"
            break
        if any("error" in o for o in outcomes):
            out["repaired"] = attempt == 0
            if attempt == 0:
                messages = [*messages, reply, *tool_results(reply, outcomes)]
                continue
            break
        rows = [row for o in outcomes for row in o["rows"]]
        out["row_count"] = len(rows)
        out["rows"] = rows[:20]
        if matches(gold, rows, loose=True):
            out["outcome"] = "correct"
        break
    out["seconds"] = round(seconds, 2)
    return out


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    seconds = [r["seconds"] for r in rows]
    ordered = sorted(seconds)
    return {
        "questions": len(rows),
        "correct": sum(r["outcome"] == "correct" for r in rows),
        "declined": sum(r["outcome"] == "declined" for r in rows),
        "wrong": sum(r["outcome"] == "wrong" for r in rows),
        "valid_tool_call": sum(bool(r.get("valid_call")) for r in rows),
        "seconds_p50": round(statistics.median(seconds), 1),
        "seconds_p95": ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))],
        "prompt_tokens_median": statistics.median(r["prompt_tokens"] for r in rows),
    }


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ("tune", "final"):
        print("usage: measure_tool.py tune|final")
        return 2
    power = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True).stdout
    conditions = {
        "mode": mode,
        "on_ac_power": "AC Power" in power,
        "load_average_at_start": os.getloadavg()[0],
    }
    print(conditions, flush=True)
    sets = {"known": [*QUESTIONS, *HOLDOUT]}
    if mode == "final":
        sets["independent"] = HOLDOUT2

    conninfo = rebuild()
    model, tokenizer = load(str(MODEL_DIR))
    runner = Runner(model, tokenizer)
    mx.reset_peak_memory()

    results: dict[str, Any] = {"conditions": conditions, "results": {}}
    for name, questions in sets.items():
        rows = []
        for question in questions:
            row = run_question(runner, conninfo, question)
            rows.append(row)
            if name == "known":
                print(f"Q{question.id} {row['outcome']} {row['seconds']}", flush=True)
                if row["outcome"] != "correct":
                    print("    ", question.text[:70])
                    print("    ", json.dumps(row.get("calls", row.get("raw_0", "")))[:300])
        results["results"][name] = {"summary": summarize(rows), "rows": rows}
        OUTPUT[mode].write_text(json.dumps(results, indent=2, default=str) + "\n")
    results["peak_memory_gb"] = round(mx.get_peak_memory() / 1e9, 2)
    OUTPUT[mode].write_text(json.dumps(results, indent=2, default=str) + "\n")
    print(json.dumps({k: v["summary"] for k, v in results["results"].items()}, indent=2))
    print("peak_memory_gb", results["peak_memory_gb"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
