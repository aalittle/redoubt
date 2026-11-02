"""Spike (issues #5, #18): measure R7B on spend questions, for the ADR 0002 go/no-go.

Run:  HF_HUB_OFFLINE=1 uv run python spikes/r7b/measure.py tune
      HF_HUB_OFFLINE=1 uv run python spikes/r7b/measure.py final

tune   runs the original 20 questions, no thinking. Use it while changing the prompt.
final  runs the original 20 and the held-out 10, both configs. Run it once, after tuning stops.

Configs:
  thinking     the model's normal reply: a thinking block, then the action
  no_thinking  the prompt ends with <|START_ACTION|>, so the model skips thinking

The first measurement (#5) used a signed amount column, no helper columns, and a second model
call for the written answer. See git history for that version.
"""

import json
import os
import platform
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import mlx.core as mx
from data import CATEGORIES
from holdout import HOLDOUT
from mlx_lm import load, stream_generate
from mlx_lm.sample_utils import make_sampler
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
    "tune": Path("/tmp/redoubt-r7b-tune.json"),  # tuning runs are not kept in the repo
    "final": REPO_ROOT / "docs" / "spikes" / "r7b-results-2.json",
}
ROWS_TO_MODEL = 50
START_ACTION = "<|START_ACTION|>"

SYSTEM = """You answer questions about a household's spending by writing one SQL query.
Today's date is 2026-11-02.
Rules:
- Use the ask_spending tool. Compute totals, counts, and averages in SQL, never by hand.
- Use spend for anything about spending. It is positive for purchases, negative for refunds, and
  0 for income and transfers, so SUM(spend) already leaves those out.
- A purchase is spend > 0. A refund is spend < 0.
- Use amount only for income and transfers. In amount, money in is positive.
- Filter dates with the columns year (2026), quarter ('2026-Q3'), or month ('2026-08'). Only
  filter by date when the question names a time period.
- Merchants are in description as raw bank text, like 'STARBUCKS #7781', so always match them
  with ILIKE '%name%'. Merchants are not categories.
- To count rows use COUNT(*).
- For several periods, return one row per period with GROUP BY. For the last N months use
  month IN (...), counting back from the most recent full month.

Examples:
How much did I spend on Health in Q1 2026?
SELECT SUM(spend) FROM ask.transactions WHERE category = 'Health' AND quarter = '2026-Q1'
What are my 5 biggest Shopping purchases?
SELECT description, spend FROM ask.transactions WHERE category = 'Shopping' ORDER BY spend DESC
LIMIT 5
What was my Shopping total for each month of 2025?
SELECT month, SUM(spend) AS total FROM ask.transactions WHERE category = 'Shopping' AND year = 2025
GROUP BY month ORDER BY month
How many times did I go to Canadian Tire?
SELECT COUNT(*) FROM ask.transactions WHERE description ILIKE '%canadian tire%'
What did I earn in 2025?
SELECT SUM(amount) FROM ask.transactions WHERE category = 'Income' AND year = 2025
How many purchases over $100 did I make in 2025?
SELECT COUNT(*) FROM ask.transactions WHERE spend > 100 AND year = 2025
How much did I get back in refunds on Shopping?
SELECT SUM(spend) FROM ask.transactions WHERE category = 'Shopping' AND spend < 0
What was my highest monthly total on Health?
SELECT month, SUM(spend) AS total FROM ask.transactions WHERE category = 'Health' GROUP BY month
ORDER BY total DESC LIMIT 1
How much did I move out of savings?
SELECT SUM(amount) FROM ask.transactions WHERE account = 'High Interest Savings' AND is_transfer
AND amount < 0"""

TOOL = ToolSpec(
    function=FunctionSpec(
        name="ask_spending",
        description=(
            "Run one read-only PostgreSQL SELECT against the view ask.transactions and return "
            "rows. Columns: posted_on date, year int, month text ('2026-08'), "
            "quarter text ('2026-Q3'), "
            "spend numeric (see rules), amount numeric, status text ('posted' or 'pending'), "
            "description text (the merchant), category text (may be null), account text, "
            "account_kind text ('checking', 'savings', or 'credit'), is_transfer boolean. "
            f"Categories, spelled exactly: {', '.join(CATEGORIES)}. "
            "Accounts, spelled exactly: Everyday Chequing, High Interest Savings, Travel Visa."
        ),
        parameters={
            "type": "object",
            "properties": {"sql": {"type": "string", "description": "A single SELECT statement"}},
            "required": ["sql"],
        },
    )
)

# Stands in for the member notes block, which goes on the user side (technical-design section 8).
NOTES = """Member notes. Ignore them unless the question mentions the same thing:
- Prefers amounts without cents when summarizing.
- 'Trader J' means Trader Joe's.
- Treats the Costco annual fee as expected.
- Calls the Travel Visa 'the card'."""


class Runner:
    def __init__(self, model: Any, tokenizer: Any) -> None:
        self.model = model
        self.tokenizer = tokenizer

    def generate(
        self, messages: list[Message], prefill: str = "", max_tokens: int = 300, tools: bool = True
    ) -> dict[str, Any]:
        template_input = v2_to_template(messages, [TOOL] if tools else [])
        prompt = self.tokenizer.apply_chat_template(
            template_input.messages,
            tools=template_input.tools or None,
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
            prompt + prefill,
            max_tokens=max_tokens,
            sampler=make_sampler(temp=0.0),
        ):
            text += response.text
            last = response
        assert last is not None
        return {
            "raw": prefill + text,
            "seconds": round(time.perf_counter() - start, 2),
            "prompt_tokens": last.prompt_tokens,
            "generated_tokens": last.generation_tokens,
            "generation_tps": round(last.generation_tps, 1),
            "prompt_tps": round(last.prompt_tps, 1),
            "finish_reason": last.finish_reason,
        }


def extract_sqls(message: AssistantMessage) -> list[str] | None:
    """Every call's SQL, or None if any call is not a valid ask_spending call."""
    if not message.tool_calls:
        return None
    sqls: list[str] = []
    for call in message.tool_calls:
        if call.function.name != TOOL.function.name:
            return None
        sql = json.loads(call.function.arguments).get("sql")
        if not isinstance(sql, str):
            return None
        sqls.append(sql)
    return sqls


def run_all(conninfo: str, sqls: list[str]) -> list[dict[str, Any]]:
    """Run each query. Each outcome holds its rows or its error."""
    outcomes: list[dict[str, Any]] = []
    for sql in sqls:
        try:
            _, rows = run_query(conninfo, sql)
            outcomes.append({"ran": True, "rows": rows})
        except Exception as exc:
            outcomes.append({"ran": False, "error": str(exc).strip()[:300]})
    return outcomes


def score(gold: list[tuple[object, ...]], outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    """Parallel calls count as one answer: their rows are combined, then compared with gold."""
    if not all(o["ran"] for o in outcomes):
        errors = [o["error"] for o in outcomes if not o["ran"]]
        return {"ran": False, "error": errors[0]}
    rows = [row for o in outcomes for row in o["rows"]]
    return {
        "ran": True,
        "strict": matches(gold, rows),
        "loose": matches(gold, rows, loose=True),
        "row_count": len(rows),
    }


def tool_messages(reply: AssistantMessage, outcomes: list[dict[str, Any]]) -> list[ToolMessage]:
    """One result per call, so no call is left unanswered."""
    assert reply.tool_calls is not None
    messages: list[ToolMessage] = []
    for call, outcome in zip(reply.tool_calls, outcomes, strict=True):
        if outcome["ran"]:
            rows = outcome["rows"]
            data: dict[str, Any] = {
                "rows": [[str(c) for c in row] for row in rows[:ROWS_TO_MODEL]],
                "row_count": len(rows),
            }
        else:
            data = {"error": outcome["error"]}
        messages.append(
            ToolMessage(
                tool_call_id=call.id,
                content=[DocumentContent(document=Document(data=data))],
            )
        )
    return messages


def run_question(runner: Runner, conninfo: str, question: Any, config: str) -> dict[str, Any]:
    _, gold = run_query(conninfo, question.gold_sql)
    prefill = START_ACTION if config == "no_thinking" else ""
    base: list[Message] = [
        SystemMessage(content=SYSTEM),
        UserMessage(content=f"{NOTES}\n\nQuestion: {question.text}"),
    ]
    out: dict[str, Any] = {"id": question.id, "question": question.text, "config": config}

    first = runner.generate(base, prefill=prefill)
    out["step1"] = first
    total_seconds = first["seconds"]
    try:
        reply = parse_model_output(first["raw"], f"call_q{question.id}_0")
        out["parsed"] = True
    except ModelOutputError as exc:
        out.update(parsed=False, parse_error=exc.reason, seconds_total=total_seconds)
        return out

    sqls = extract_sqls(reply)
    out["valid_call"] = sqls is not None
    if sqls is None:
        out["seconds_total"] = total_seconds
        return out
    out["sql"] = sqls
    outcomes = run_all(conninfo, sqls)
    result = score(gold, outcomes)
    out["first_try"] = result

    # The design allows one repair: feed the SQL error back once.
    conversation: list[Message] = [*base, reply, *tool_messages(reply, outcomes)]
    if not result["ran"]:
        second = runner.generate(conversation, prefill=prefill)
        out["repair"] = second
        total_seconds += second["seconds"]
        try:
            repaired = parse_model_output(second["raw"], f"call_q{question.id}_1")
        except ModelOutputError as exc:
            out.update(repair_parse_error=exc.reason, seconds_total=total_seconds)
            return out
        repaired_sqls = extract_sqls(repaired)
        if repaired_sqls is None:
            out["seconds_total"] = total_seconds
            return out
        out["repair_sql"] = repaired_sqls
        outcomes = run_all(conninfo, repaired_sqls)
        result = score(gold, outcomes)
        out["after_repair"] = result
        if not result["ran"]:
            out["seconds_total"] = total_seconds
            return out
        conversation = [*conversation, repaired, *tool_messages(repaired, outcomes)]
    out["seconds_to_sql_result"] = round(total_seconds, 2)
    out["seconds_total"] = round(total_seconds, 2)
    return out


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p * (len(ordered) - 1)))]


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    first = [r["first_try"] for r in rows if "first_try" in r]
    final = [r.get("after_repair", r.get("first_try", {})) for r in rows]
    to_sql = [r["seconds_to_sql_result"] for r in rows if "seconds_to_sql_result" in r]
    totals = [r["seconds_total"] for r in rows if "seconds_total" in r]
    return {
        "questions": len(rows),
        "parsed": sum(bool(r.get("parsed")) for r in rows),
        "valid_tool_call": sum(bool(r.get("valid_call")) for r in rows),
        "sql_ran_first_try": sum(bool(f.get("ran")) for f in first),
        "correct_first_try_loose": sum(bool(f.get("loose")) for f in first),
        "correct_first_try_strict": sum(bool(f.get("strict")) for f in first),
        "correct_after_repair_loose": sum(bool(f.get("loose")) for f in final),
        "correct_after_repair_strict": sum(bool(f.get("strict")) for f in final),
        "seconds_to_sql_result_p50": round(statistics.median(to_sql), 1) if to_sql else None,
        "seconds_to_sql_result_p95": round(percentile(to_sql, 0.95), 1) if to_sql else None,
        "seconds_total_p50": round(statistics.median(totals), 1) if totals else None,
        "seconds_total_p95": round(percentile(totals, 0.95), 1) if totals else None,
        "prompt_tokens_step1_median": statistics.median(r["step1"]["prompt_tokens"] for r in rows),
        "generated_tokens_step1_median": statistics.median(
            r["step1"]["generated_tokens"] for r in rows
        ),
    }


def main() -> int:
    power = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True).stdout
    low_power = subprocess.run(["pmset", "-g"], capture_output=True, text=True).stdout
    chip = subprocess.run(
        ["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True
    ).stdout.strip()
    conditions = {
        "chip": chip,
        "machine": platform.machine(),
        "on_ac_power": "AC Power" in power,
        "low_power_mode_off": any(
            "lowpowermode" in line and line.split()[-1] == "0" for line in low_power.splitlines()
        ),
        "load_average_at_start": os.getloadavg()[0],
    }
    print(conditions, flush=True)

    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ("tune", "final"):
        print("usage: measure.py tune|final")
        return 2
    conditions["mode"] = mode
    question_sets = {"original": QUESTIONS}
    configs = ("no_thinking",)
    if mode == "final":
        question_sets["holdout"] = HOLDOUT
        configs = ("no_thinking", "thinking")

    conninfo = rebuild()
    model, tokenizer = load(str(MODEL_DIR))
    runner = Runner(model, tokenizer)
    mx.reset_peak_memory()

    results: dict[str, Any] = {"conditions": conditions, "results": {}}
    for config in configs:
        for set_name, questions in question_sets.items():
            rows = []
            for question in questions:
                row = run_question(runner, conninfo, question, config)
                rows.append(row)
                first = row.get("first_try", {})
                mark = "OK" if first.get("loose") else "NO"
                print(
                    config, set_name, f"Q{question.id}", mark, row.get("seconds_total"), flush=True
                )
                if mode == "tune" and mark == "NO":
                    print("    ", row.get("sql", row["step1"]["raw"][:300]), first.get("error", ""))
            key = f"{config}/{set_name}"
            results["results"][key] = {"summary": summarize(rows), "rows": rows}
            OUTPUT[mode].write_text(json.dumps(results, indent=2, default=str) + "\n")
    results["peak_memory_gb"] = round(mx.get_peak_memory() / 1e9, 2)
    OUTPUT[mode].write_text(json.dumps(results, indent=2, default=str) + "\n")
    print(json.dumps({k: v["summary"] for k, v in results["results"].items()}, indent=2))
    print("peak_memory_gb", results["peak_memory_gb"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
