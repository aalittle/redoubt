"""Spike (issue #26): simpler views plus an SQL checker, against the frozen #18 setup.

Run:  HF_HUB_OFFLINE=1 uv run python spikes/r7b/measure26.py tune
      HF_HUB_OFFLINE=1 uv run python spikes/r7b/measure26.py final

tune   the new setup on the 42 questions already seen (#5, #18, #21). Change the prompt, views
       and checker only while running this.
final  the 36 held-out questions (holdout3.py), once, after the setup is frozen and committed:
       the frozen #18 setup (measure.py, unchanged) as the baseline, then the new setup.

Each answer is one of three outcomes, which is what the bar in #26 is about:
  correct    the query ran and its rows match gold
  declined   nothing is shown: no valid call, the SQL failed after the one repair, or the
             checker flagged it again after the repair
  wrong      the query ran and returned rows that do not match gold: a confident wrong answer

Both setups use measure.py's Runner (greedy decoding, no thinking, the same notes block), so the
only differences are the read surface, the prompt that describes it, and the checker.
"""

import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import measure
from holdout import HOLDOUT
from holdout2 import HOLDOUT2
from holdout3 import HOLDOUT3, TAGS
from measure import (
    MODEL_DIR,
    NOTES,
    START_ACTION,
    Runner,
    extract_sqls,
    run_all,
    tool_messages,
)
from mlx_lm import load
from questions import QUESTIONS
from scoring import matches
from spike_db import rebuild, run_query
from sql_checker import Flag, check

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
from redoubt.providers.r7b_template import ModelOutputError, parse_model_output

REPO_ROOT = Path(__file__).resolve().parents[2]
OUTPUT = {
    "tune": Path("/tmp/redoubt-r7b-26-tune.json"),  # tuning runs are not kept in the repo
    "final": REPO_ROOT / "docs" / "spikes" / "r7b-results-4-views-checker.json",
}
# Questions whose answer is meaningfully negative. Elsewhere the sign is ignored, because "how
# much did I spend" can fairly come back as -812.45 or 812.45 (scoring.py). Q327's net shopping
# is -13.34 because a refund beat that month's purchases; +13.34 would be wrong. Set before any
# run of the held-out set.
SIGN_MATTERS = frozenset({327})

SYSTEM = """You answer questions about a household's spending by writing one SQL query.
Today's date is 2026-11-02.
Rules:
- Use the ask_spending tool. Compute totals, counts, and averages in SQL, never by hand.
- Use spend for anything about spending. It is positive for purchases, negative for refunds, and
  0 for income and transfers, so SUM(spend) already leaves those out.
- A purchase is spend > 0. A refund is spend < 0.
- Use income for money earned. Use amount only for transfers. In amount, money in is positive.
- Filter dates with the columns year (2026), quarter ('2026-Q3'), or month ('2026-08'). Only
  filter by date when the question names a time period.
- Match merchants on merchant, the cleaned name, like merchant = 'STARBUCKS'. Merchants are not
  categories.
- For totals per month, or months with no spending, use money.monthly_spend: it has one row for
  every month and category, with spend 0 when there was none.
- Rows with no category have category 'Uncategorized'.
- To count rows use COUNT(*).
- For several periods, return one row per period with GROUP BY. For the last N months use
  month IN (...), counting back from the most recent full month.

Examples:
How much did I spend on Health in Q1 2026?
SELECT SUM(spend) FROM money.transactions WHERE category = 'Health' AND quarter = '2026-Q1'
What are my 5 biggest Shopping purchases?
SELECT merchant, spend FROM money.transactions WHERE category = 'Shopping' ORDER BY spend DESC
LIMIT 5
What was my average monthly spend on Dining in 2026?
SELECT AVG(spend) FROM money.monthly_spend WHERE category = 'Dining' AND month LIKE '2026-%'
How many times did I go to Canadian Tire?
SELECT COUNT(*) FROM money.transactions WHERE merchant = 'CANADIAN TIRE' AND spend > 0
What did I earn in 2025?
SELECT SUM(income) FROM money.transactions WHERE year = 2025
On which weekday do I spend most on Gas?
SELECT weekday, SUM(spend) AS total FROM money.transactions WHERE category = 'Gas'
GROUP BY weekday ORDER BY total DESC LIMIT 1
How much did I get back in refunds on Shopping?
SELECT SUM(spend) FROM money.transactions WHERE category = 'Shopping' AND spend < 0
How much did I move out of savings?
SELECT SUM(amount) FROM money.transactions WHERE account = 'High Interest Savings'
AND is_transfer AND amount < 0"""


def tool_spec(merchants: list[str], categories: list[str]) -> ToolSpec:
    return ToolSpec(
        function=FunctionSpec(
            name="ask_spending",
            description=(
                "Run one read-only PostgreSQL SELECT and return rows. Two views.\n"
                "money.transactions, one row per transaction: posted_on date, year int, "
                "month text ('2026-08'), quarter text ('2026-Q3'), weekday text ('Monday'), "
                "spend numeric (see rules), income numeric, amount numeric, "
                "status text ('posted' or 'pending'), merchant text (cleaned name), "
                "description text (raw bank text), category text, account text, "
                "account_kind text ('checking', 'savings', or 'credit'), is_transfer boolean.\n"
                "money.monthly_spend, one row per month and spending category: month text, "
                "category text, spend numeric, purchases int.\n"
                f"Categories, spelled exactly: {', '.join(categories)}.\n"
                f"Merchants, spelled exactly: {', '.join(merchants)}.\n"
                "Accounts, spelled exactly: Everyday Chequing, High Interest Savings, Travel Visa."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "sql": {"type": "string", "description": "A single SELECT statement"}
                },
                "required": ["sql"],
            },
        )
    )


class ToolRunner(Runner):
    """measure.Runner, but with this setup's tool instead of the frozen one."""

    def __init__(self, model: Any, tokenizer: Any, tool: ToolSpec) -> None:
        super().__init__(model, tokenizer)
        self.tool = tool

    def generate(
        self, messages: list[Message], prefill: str = "", max_tokens: int = 300, tools: bool = True
    ) -> dict[str, Any]:
        frozen = measure.TOOL
        measure.TOOL = self.tool  # Runner.generate reads the module's TOOL
        try:
            return super().generate(messages, prefill, max_tokens, tools)
        finally:
            measure.TOOL = frozen


def is_correct(question_id: int, gold: list[tuple[object, ...]], rows: list[Any]) -> bool:
    return matches(gold, rows, loose=question_id not in SIGN_MATTERS)


def rows_of(outcomes: list[dict[str, Any]]) -> list[Any] | None:
    if not all(o["ran"] for o in outcomes):
        return None
    return [row for o in outcomes for row in o["rows"]]


def outcome_of(question_id: int, gold: list[Any], outcomes: list[dict[str, Any]] | None) -> str:
    rows = rows_of(outcomes) if outcomes is not None else None
    if rows is None:
        return "declined"
    return "correct" if is_correct(question_id, gold, rows) else "wrong"


def flag_messages(reply: AssistantMessage, flags: list[list[Flag]]) -> list[ToolMessage]:
    """The checker's messages, one result per call, so the model can make its one repair."""
    assert reply.tool_calls is not None
    messages: list[ToolMessage] = []
    for call, call_flags in zip(reply.tool_calls, flags, strict=True):
        if call_flags:
            data: dict[str, Any] = {"error": "Not run. " + " ".join(f.message for f in call_flags)}
        else:
            data = {"error": "Not run, because another query in this answer was rejected."}
        messages.append(
            ToolMessage(
                tool_call_id=call.id, content=[DocumentContent(document=Document(data=data))]
            )
        )
    return messages


def parse(raw: str, call_id: str) -> AssistantMessage | None:
    try:
        return parse_model_output(raw, call_id)
    except ModelOutputError:
        return None


def run_new(runner: ToolRunner, conninfo: str, question: Any) -> dict[str, Any]:
    _, gold = run_query(conninfo, question.gold_sql)
    out: dict[str, Any] = {"id": question.id, "question": question.text}
    base: list[Message] = [
        SystemMessage(content=SYSTEM),
        UserMessage(content=f"{NOTES}\n\nQuestion: {question.text}"),
    ]
    first = runner.generate(base, prefill=START_ACTION)
    out["step1"] = first
    reply = parse(first["raw"], f"call_q{question.id}_0")
    sqls = extract_sqls(reply) if reply is not None else None
    if reply is None or sqls is None:
        out["outcome"] = "declined"
        out["why"] = "no valid tool call"
        return out
    out["sql"] = sqls
    flags = [check(sql) for sql in sqls]
    outcomes = run_all(conninfo, sqls)  # run even when flagged, to count false alarms
    out["first_outcome"] = outcome_of(question.id, gold, outcomes)
    out["flags"] = [[f.rule for f in fs] for fs in flags]
    flagged = any(flags)
    if not flagged and rows_of(outcomes) is not None:
        out["outcome"] = out["first_outcome"]
        return out

    # One repair: the checker's message if it flagged, otherwise the SQL error.
    if flagged:
        feedback = flag_messages(reply, flags)
        out["repair_reason"] = "flagged"
    else:
        feedback = tool_messages(reply, outcomes)
        out["repair_reason"] = "sql_error"
    second = runner.generate([*base, reply, *feedback], prefill=START_ACTION)
    out["repair"] = second
    repaired = parse(second["raw"], f"call_q{question.id}_1")
    repaired_sqls = extract_sqls(repaired) if repaired is not None else None
    if repaired_sqls is None:
        out["outcome"] = "declined"
        out["why"] = "no valid tool call in the repair"
        return out
    out["repair_sql"] = repaired_sqls
    repair_flags = [check(sql) for sql in repaired_sqls]
    out["repair_flags"] = [[f.rule for f in fs] for fs in repair_flags]
    if any(repair_flags):
        out["outcome"] = "declined"
        out["why"] = "the checker flagged the repair too"
        return out
    out["outcome"] = outcome_of(question.id, gold, run_all(conninfo, repaired_sqls))
    if out["outcome"] == "declined":
        out["why"] = "the repaired SQL failed"
    return out


def run_baseline(runner: Runner, conninfo: str, question: Any) -> dict[str, Any]:
    """The frozen #18 setup, unchanged, classified into the same three outcomes."""
    row = measure.run_question(runner, conninfo, question, "no_thinking")
    _, gold = run_query(conninfo, question.gold_sql)
    final = row.get("after_repair", row.get("first_try"))
    if final is None or not final.get("ran"):
        row["outcome"] = "declined"
        return row
    sqls = row.get("repair_sql", row.get("sql"))
    row["outcome"] = outcome_of(question.id, gold, run_all(conninfo, sqls))
    return row


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    counts = Counter(r["outcome"] for r in rows)
    summary: dict[str, Any] = {
        "questions": len(rows),
        "correct": counts["correct"],
        "declined": counts["declined"],
        "wrong_but_confident": counts["wrong"],
    }
    first = [r for r in rows if "first_outcome" in r]
    if first:
        flagged = [r for r in first if any(r["flags"])]
        correct_first = [r for r in first if r["first_outcome"] == "correct"]
        summary["checker"] = {
            "first_queries_flagged": len(flagged),
            "correct_first_queries": len(correct_first),
            "correct_first_queries_flagged": sum(any(r["flags"]) for r in correct_first),
            "flagged_wrong_first_queries": sum(r["first_outcome"] != "correct" for r in flagged),
            "repairs_after_flag": sum(r.get("repair_reason") == "flagged" for r in rows),
            "repairs_after_flag_that_fixed_it": sum(
                r.get("repair_reason") == "flagged" and r["outcome"] == "correct" for r in rows
            ),
            "repairs_after_sql_error_that_fixed_it": sum(
                r.get("repair_reason") == "sql_error" and r["outcome"] == "correct" for r in rows
            ),
            "declined_by_checker": sum(
                r.get("why") == "the checker flagged the repair too" for r in rows
            ),
        }
    return summary


def by_tag(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        tag: summarize([r for r in rows if TAGS[r["id"]] == tag]) for tag in ("everyday", "hard")
    }


def names(conninfo: str, sql: str) -> list[str]:
    return [str(row[0]) for row in run_query(conninfo, sql)[1]]


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ("tune", "final"):
        print("usage: measure26.py tune|final")
        return 2
    assert os.environ.get("HF_HUB_OFFLINE") == "1"
    conninfo = rebuild()
    tool = tool_spec(
        names(conninfo, "select distinct merchant from money.transactions order by 1"),
        names(conninfo, "select distinct category from money.transactions order by 1"),
    )
    model, tokenizer = load(str(MODEL_DIR))
    new_runner = ToolRunner(model, tokenizer, tool)
    results: dict[str, Any] = {"mode": mode}

    if mode == "tune":
        rows = []
        for question in [*QUESTIONS, *HOLDOUT, *HOLDOUT2]:
            row = run_new(new_runner, conninfo, question)
            rows.append(row)
            print(f"Q{question.id}", row["outcome"], row.get("flags", ""), flush=True)
            if row["outcome"] != "correct":
                print("    ", row.get("sql"), row.get("repair_sql", ""), row.get("why", ""))
        results["new"] = {"summary": summarize(rows), "rows": rows}
    else:
        frozen_runner = Runner(model, tokenizer)
        for name, run in (("baseline", run_baseline), ("new", run_new)):
            rows = []
            for question in HOLDOUT3:
                runner = frozen_runner if name == "baseline" else new_runner
                row = run(runner, conninfo, question)
                rows.append(row)
                print(name, f"Q{question.id}", row["outcome"], flush=True)
            results[name] = {"summary": summarize(rows), "by_tag": by_tag(rows), "rows": rows}
            OUTPUT[mode].write_text(json.dumps(results, indent=2, default=str) + "\n")

    OUTPUT[mode].write_text(json.dumps(results, indent=2, default=str) + "\n")
    for name in ("baseline", "new"):
        if name in results:
            print(name, json.dumps(results[name]["summary"], indent=2))
            if "by_tag" in results[name]:
                print(name, "by tag", json.dumps(results[name]["by_tag"], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
