# ruff: noqa: E501
"""Spike (issue #57): read the question in code, then a template or R7B, against the frozen #18 setup.

Run:  HF_HUB_OFFLINE=1 PYTHONPATH=spikes/r7b uv run python spikes/r7b/measure57.py tune
      HF_HUB_OFFLINE=1 PYTHONPATH=spikes/r7b uv run python spikes/r7b/measure57.py final

tune   the new setup on the 42 questions already seen. Change the reader, vocabulary, templates
       and meaning check only while running this.
final  the 40 held-out questions (holdout4.py), once, after the setup is frozen and committed:
       the frozen #18 setup (measure.py, unchanged) as the baseline, then the new setup.

Outcomes as in #26: correct, declined (nothing shown), wrong (rows shown that do not match gold).

Scoring, written before any run: rows match gold as in scoring.py, sign ignored, and text compared
after removing a trailing store number or ' REFUND' (so 'LOBLAWS' matches 'LOBLAWS 1023').
"""

import json
import os
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import measure
from holdout import HOLDOUT
from holdout2 import HOLDOUT2
from holdout4 import HOLDOUT4, TAGS
from measure import NOTES, START_ACTION, SYSTEM, Runner, extract_sqls, run_all, tool_messages
from mlx_lm import load
from pack_vocab import vocabulary
from questions import QUESTIONS
from reading import Reading, read_question
from route57 import KIND_PROMPT, hints, kind_from_words, meaning_check, parse_kind, template_sql
from scoring import matches
from spike_db import rebuild, run_query

from redoubt.messages import (
    AssistantMessage,
    Document,
    DocumentContent,
    Message,
    SystemMessage,
    ToolMessage,
    UserMessage,
)
from redoubt.providers.r7b_template import ModelOutputError, parse_model_output

TODAY = date(2026, 11, 2)
REPO_ROOT = Path(__file__).resolve().parents[2]
OUTPUT = {
    "tune": Path("/tmp/redoubt-r7b-57-tune.json"),
    "final": REPO_ROOT / "docs" / "spikes" / "r7b-results-5-reading.json",
}


def label(cell: object) -> object:
    """Drop a trailing store number or ' REFUND' from text, so cleaned names still match."""
    if isinstance(cell, str):
        text = re.sub(r"\s+refund$", "", cell.strip(), flags=re.IGNORECASE)
        return re.sub(r"\s+\S*\d\S*$", "", text) if re.search(r"[a-zA-Z]", text) else cell
    return cell


def is_correct(gold: list[Any], rows: list[Any]) -> bool:
    relabel = lambda rs: [tuple(label(c) for c in r) for r in rs]  # noqa: E731
    return matches(relabel(gold), relabel(rows), loose=True)


def rows_of(outcomes: list[dict[str, Any]]) -> list[Any] | None:
    if not all(o["ran"] for o in outcomes):
        return None
    return [row for o in outcomes for row in o["rows"]]


def outcome_of(gold: list[Any], outcomes: list[dict[str, Any]]) -> str:
    rows = rows_of(outcomes)
    if rows is None:
        return "declined"
    return "correct" if is_correct(gold, rows) else "wrong"


def parse(raw: str, call_id: str) -> AssistantMessage | None:
    try:
        return parse_model_output(raw, call_id)
    except ModelOutputError:
        return None


def label_kind(runner: Runner, question: str) -> tuple[str, str]:
    reply = runner.generate(
        [SystemMessage(content=KIND_PROMPT), UserMessage(content=f"Question: {question}")],
        max_tokens=20,
        tools=False,
    )
    return parse_kind(reply["raw"]), reply["raw"]


def check_messages(reply: AssistantMessage, problems: list[str]) -> list[ToolMessage]:
    assert reply.tool_calls is not None
    data = {"error": "Not run. " + " ".join(problems)}
    return [
        ToolMessage(tool_call_id=call.id, content=[DocumentContent(document=Document(data=data))])
        for call in reply.tool_calls
    ]


def run_new(runner: Runner, conninfo: str, vocab: Any, question: Any) -> dict[str, Any]:
    _, gold = run_query(conninfo, question.gold_sql)
    reading: Reading = read_question(question.text, vocab, TODAY)
    # Word rules first; R7B labels the kind only when no rule settles it.
    ruled = kind_from_words(question.text)
    if ruled is not None:
        reading.kind, kind_raw = ruled, "rule"
    else:
        reading.kind, kind_raw = label_kind(runner, question.text)
    out: dict[str, Any] = {
        "id": question.id,
        "question": question.text,
        "reading": reading.describe(),
        "kind_raw": kind_raw,
    }
    sql, why_not = template_sql(question.text, reading)
    if sql is not None:
        out.update(route="template", sql=[sql])
        out["outcome"] = outcome_of(gold, run_all(conninfo, [sql]))
        if out["outcome"] == "declined":
            out["why"] = "the template SQL failed"
        return out

    out.update(route="r7b", why_not_template=why_not)
    note = hints(reading)
    base: list[Message] = [
        SystemMessage(content=SYSTEM),
        UserMessage(
            content=f"{NOTES}\n\nQuestion: {question.text}" + (f"\n\n{note}" if note else "")
        ),
    ]
    first = runner.generate(base, prefill=START_ACTION)
    reply = parse(first["raw"], f"call_q{question.id}_0")
    sqls = extract_sqls(reply) if reply is not None else None
    if reply is None or sqls is None:
        out.update(outcome="declined", why="no valid tool call", raw=first["raw"][:400])
        return out
    out["sql"] = sqls
    problems = [p for s in sqls for p in meaning_check(s, reading)]
    outcomes = run_all(conninfo, sqls)  # run even when flagged, to count false alarms
    out["first_outcome"] = outcome_of(gold, outcomes)
    out["problems"] = problems
    if not problems and rows_of(outcomes) is not None:
        out["outcome"] = out["first_outcome"]
        return out

    if problems:
        feedback, out["repair_reason"] = check_messages(reply, problems), "meaning_check"
    else:
        feedback, out["repair_reason"] = tool_messages(reply, outcomes), "sql_error"
    second = runner.generate([*base, reply, *feedback], prefill=START_ACTION)
    repaired = parse(second["raw"], f"call_q{question.id}_1")
    repaired_sqls = extract_sqls(repaired) if repaired is not None else None
    if repaired_sqls is None:
        out.update(outcome="declined", why="no valid tool call in the repair")
        return out
    out["repair_sql"] = repaired_sqls
    again = [p for s in repaired_sqls for p in meaning_check(s, reading)]
    out["repair_problems"] = again
    if again:
        out.update(outcome="declined", why="the meaning check flagged the repair too")
        return out
    out["outcome"] = outcome_of(gold, run_all(conninfo, repaired_sqls))
    if out["outcome"] == "declined":
        out["why"] = "the repaired SQL failed"
    return out


def run_baseline(runner: Runner, conninfo: str, question: Any) -> dict[str, Any]:
    row = measure.run_question(runner, conninfo, question, "no_thinking")
    _, gold = run_query(conninfo, question.gold_sql)
    final = row.get("after_repair", row.get("first_try"))
    if final is None or not final.get("ran"):
        row["outcome"] = "declined"
        return row
    row["outcome"] = outcome_of(gold, run_all(conninfo, row.get("repair_sql", row.get("sql"))))
    return row


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    counts = Counter(r["outcome"] for r in rows)
    summary: dict[str, Any] = {
        "questions": len(rows),
        "correct": counts["correct"],
        "declined": counts["declined"],
        "wrong_but_confident": counts["wrong"],
    }
    if any("route" in r for r in rows):
        templates = [r for r in rows if r.get("route") == "template"]
        model = [r for r in rows if r.get("route") == "r7b"]
        first = [r for r in model if "first_outcome" in r]
        correct_first = [r for r in first if r["first_outcome"] == "correct"]
        summary.update(
            template_questions=len(templates),
            template_correct=sum(r["outcome"] == "correct" for r in templates),
            r7b_questions=len(model),
            r7b_correct=sum(r["outcome"] == "correct" for r in model),
            meaning_check_flagged_first=sum(bool(r["problems"]) for r in first),
            meaning_check_flagged_correct_first=sum(bool(r["problems"]) for r in correct_first),
            correct_first_queries=len(correct_first),
            repairs_after_flag_that_fixed_it=sum(
                r.get("repair_reason") == "meaning_check" and r["outcome"] == "correct"
                for r in model
            ),
            declined_by_meaning_check=sum(
                r.get("why") == "the meaning check flagged the repair too" for r in model
            ),
        )
    return summary


def by_tag(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {t: summarize([r for r in rows if TAGS[r["id"]] == t]) for t in ("everyday", "hard")}


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ("tune", "final"):
        print("usage: measure57.py tune|final")
        return 2
    assert os.environ.get("HF_HUB_OFFLINE") == "1"
    conninfo = rebuild()
    vocab = vocabulary(conninfo)
    model, tokenizer = load(str(measure.MODEL_DIR))
    runner = Runner(model, tokenizer)
    results: dict[str, Any] = {"mode": mode, "today": TODAY.isoformat()}

    if mode == "tune":
        rows = []
        for question in [*QUESTIONS, *HOLDOUT, *HOLDOUT2]:
            row = run_new(runner, conninfo, vocab, question)
            rows.append(row)
            print(f"Q{question.id}", row["outcome"], row["route"], "|", row["reading"], flush=True)
            if row["outcome"] != "correct":
                print(
                    "    ",
                    row.get("sql"),
                    row.get("repair_sql", ""),
                    row.get("why", ""),
                    row.get("why_not_template", ""),
                    row.get("problems", ""),
                )
        results["new"] = {"summary": summarize(rows), "rows": rows}
    else:
        for name in ("baseline", "new"):
            rows = []
            for question in HOLDOUT4:
                if name == "baseline":
                    row = run_baseline(runner, conninfo, question)
                else:
                    row = run_new(runner, conninfo, vocab, question)
                rows.append(row)
                print(name, f"Q{question.id}", row["outcome"], row.get("route", ""), flush=True)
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
