# ruff: noqa: E501
"""Issue #66: score `redoubt ask`'s reader against PRD metric 2 (as drafted in #65).

Run from the repo root:
  PYTHONPATH=spikes/r7b uv run python spikes/r7b/measure_reading.py tune
  HF_HUB_OFFLINE=1 PYTHONPATH=spikes/r7b uv run python spikes/r7b/measure_reading.py final

tune   the reader on questions already seen (QUESTIONS, HOLDOUT to HOLDOUT4): correctness only.
       Change the reader only while running this.
final  held-out set 5 (holdout5.py), once, after the reader is frozen in a commit. Then the frozen
       #18 setup (R7B writing SQL alone) on the same set, for gate 3.

The reader under test is the production code, examples/household_finance/reading.py: the same
read, correction and SQL-building path as `redoubt ask`. Only the database differs: the spike
database (spike_db.py), read as its read-only role, because the gold answers were written for it.

Scoring, written before the final run:
- A number matches gold as in measure57.is_correct: to the cent, sign ignored, rows in any order,
  a trailing store number or ' REFUND' dropped from text.
- First answer: the question alone. Outcome correct, wrong (rows that don't match), declined (no
  SQL), or failed (the SQL errored; no number was shown, so it is not a wrong answer).
- The shown reading equals the gold reading when every field below is equal. Gold kind "outside"
  equals nothing. Lists compare as sets, ignoring case. months compare as sets, None = all dates.
  n is compared only for top_n; group_by only for kinds that group. min_amount compares as a
  number.
- Silent wrong: a wrong first answer whose reading equals gold. Gate 1: 0.
- Correction: when the first answer is not correct, gold is not "outside", and the reading differs
  from gold in exactly one field, the scorer sets that field to its gold value once and asks
  again. Two or more differing fields, or none: no correction.
- Changed after the final run (Dec 22, 2026), at the owner's call: the rules written before the
  run also gave a decline whose reading already equaled gold one confirming correction. The PRD
  wording corrects only a field that differs, so that rule was dropped. It changed one question
  (537). `rescore` applies this to the saved run without running it again; the frozen run's file
  keeps the old score.
- Gate 2: correct first time or after that one correction, for at least 90% of the set.
- Gate 3: correct first time at least as often as the frozen #18 R7B setup on the same set.
"""

import json
import math
import os
import sys
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from household_finance.reading import (
    BY_PERIOD,
    GROUPED,
    FinanceReader,
    FinanceReading,
    Vocabulary,
    build_sql,
)
from measure57 import is_correct
from spike_db import rebuild, run_query

from redoubt.tools import ToolResult

TODAY = date(2026, 11, 2)
REPO_ROOT = Path(__file__).resolve().parents[2]
OUTPUT = {
    "tune": Path("/tmp/redoubt-reading-tune.json"),
    "final": REPO_ROOT / "docs" / "spikes" / "reading-results-holdout5.json",
    "rescore": REPO_ROOT / "docs" / "spikes" / "reading-results-holdout5-prd-wording.json",
}
LIST_FIELDS = ("categories", "merchants", "accounts", "excluded_categories", "excluded_merchants")


def vocabulary(conninfo: str) -> Vocabulary:
    def names(sql: str) -> list[str]:
        return [str(r[0]) for r in run_query(conninfo, sql)[1] if r[0] is not None]

    return Vocabulary.from_names(
        names("select distinct description from ask.transactions order by 1"),
        names("select distinct category from ask.transactions order by 1"),
        names("select distinct account from ask.transactions order by 1"),
    )


def unused_runner(sql: str) -> ToolResult:
    raise AssertionError("the scorer runs SQL itself")


def answer(
    conninfo: str, vocab: Vocabulary, reading: FinanceReading, gold: list[Any]
) -> tuple[str, str | None]:
    sql, _ = build_sql(reading, vocab)
    if sql is None:
        return "declined", None
    try:
        _, rows = run_query(conninfo, sql)
    except Exception:
        return "failed", sql
    return ("correct" if is_correct(gold, rows) else "wrong"), sql


def _set(values: Any) -> set[str]:
    return {str(v).lower() for v in (values or [])}


def differences(reading: FinanceReading, gold: dict[str, Any]) -> list[str]:
    if gold["kind"] == "outside":
        return ["kind"]
    diff: list[str] = []
    if reading.kind != gold["kind"]:
        diff.append("kind")
    if reading.measure != (gold.get("measure") or "spend"):
        diff.append("measure")
    for name in LIST_FIELDS:
        if _set(getattr(reading, name)) != _set(gold.get(name)):
            diff.append(name)
    gold_months = gold.get("months")
    if (None if reading.months is None else set(reading.months)) != (
        None if gold_months is None else set(gold_months)
    ):
        diff.append("months")
    if reading.status != gold.get("status"):
        diff.append("status")
    gold_min = gold.get("min_amount")
    if (reading.min_amount is None) != (gold_min is None) or (
        gold_min is not None and reading.min_amount != Decimal(str(gold_min))
    ):
        diff.append("min_amount")
    if gold["kind"] == "top_n" and reading.n != gold.get("n"):
        diff.append("n")
    if (gold["kind"] in GROUPED or gold["kind"] in BY_PERIOD) and reading.group_by != gold.get(
        "group_by"
    ):
        diff.append("group_by")
    return diff


def correction_value(name: str, gold: dict[str, Any]) -> str:
    value = gold.get(name)
    if name in LIST_FIELDS:
        empty = "any" if name in ("categories", "merchants", "accounts") else "none"
        return ",".join(str(v) for v in value) if value else empty
    if name == "months":
        return ",".join(value) if value else "all"
    if name == "status":
        return value or "any"
    if name == "measure":
        return value or "spend"
    if name == "min_amount":
        return "none" if value is None else str(value)
    return str(value)


def score_one(
    conninfo: str,
    vocab: Vocabulary,
    reader: FinanceReader,
    question: Any,
    gold_reading: dict[str, Any],
) -> dict[str, Any]:
    _, gold = run_query(conninfo, question.gold_sql)
    first = reader.structured(question.text, {})
    first_outcome, first_sql = answer(conninfo, vocab, first, gold)
    diff = differences(first, gold_reading)
    row: dict[str, Any] = {
        "id": question.id,
        "first": first_outcome,
        "first_sql": first_sql,
        "differs": diff,
        "silent_wrong": first_outcome == "wrong" and not diff,
        "reading": {f.name: f.value for f in reader.read(question.text, {}).fields},
        "why_declined": [why for _, why in first.problems],
    }
    final = first_outcome
    if first_outcome != "correct" and gold_reading["kind"] != "outside":
        correction: dict[str, str] | None = None
        if len(diff) == 1:
            correction = {diff[0]: correction_value(diff[0], gold_reading)}
        if correction is not None:
            second = reader.structured(question.text, correction)
            final, second_sql = answer(conninfo, vocab, second, gold)
            row.update(correction=correction, second=final, second_sql=second_sql)
    row["final"] = final
    return row


def summarize(rows: list[dict[str, Any]], tags: dict[int, str] | None = None) -> dict[str, Any]:
    n = len(rows)
    first = Counter(r["first"] for r in rows)
    summary: dict[str, Any] = {
        "questions": n,
        "first_correct": first["correct"],
        "first_wrong": first["wrong"],
        "first_declined": first["declined"],
        "first_failed": first["failed"],
        "silent_wrong": sum(r["silent_wrong"] for r in rows),
        "correct_after_one_correction": sum(r["final"] == "correct" for r in rows),
        "corrections_used": sum("correction" in r for r in rows),
        "corrections_by_field": dict(Counter(k for r in rows for k in r.get("correction", {}))),
        "caught_by_field": dict(
            Counter(f for r in rows if r["first"] == "wrong" and r["differs"] for f in r["differs"])
        ),
        "wrong_fields_on_first_reading": dict(Counter(len(r["differs"]) for r in rows)),
        "gate_2_needs": math.ceil(0.9 * n),
    }
    if tags:
        summary["by_tag"] = {
            t: {
                "questions": sum(tags[r["id"]] == t for r in rows),
                "first_correct": sum(tags[r["id"]] == t and r["first"] == "correct" for r in rows),
                "correct_after": sum(tags[r["id"]] == t and r["final"] == "correct" for r in rows),
            }
            for t in sorted(set(tags.values()))
        }
    return summary


def tune(conninfo: str, vocab: Vocabulary, reader: FinanceReader) -> None:
    from holdout import HOLDOUT
    from holdout2 import HOLDOUT2
    from holdout3 import HOLDOUT3
    from holdout4 import HOLDOUT4
    from questions import QUESTIONS

    counts: Counter[str] = Counter()
    for question in [*QUESTIONS, *HOLDOUT, *HOLDOUT2, *HOLDOUT3, *HOLDOUT4]:
        _, gold = run_query(conninfo, question.gold_sql)
        reading = reader.structured(question.text, {})
        outcome, sql = answer(conninfo, vocab, reading, gold)
        counts[outcome] += 1
        if outcome != "correct":
            shown = " · ".join(
                f.value
                for f in reader.read(question.text, {}).fields
                if f.value not in ("any", "none", "not used")
            )
            print(
                f"Q{question.id} {outcome}: {question.text}\n    {shown}\n    {sql or [w for _, w in reading.problems]}"
            )
    print(dict(counts))


def final(conninfo: str, vocab: Vocabulary, reader: FinanceReader) -> int:
    from holdout5 import HOLDOUT5, TAGS
    from holdout5_readings import EXPECTED
    from measure57 import run_baseline

    assert sorted(EXPECTED) == sorted(q.id for q in HOLDOUT5), "every question needs a gold reading"
    rows = [score_one(conninfo, vocab, reader, q, EXPECTED[q.id]) for q in HOLDOUT5]
    results: dict[str, Any] = {
        "today": TODAY.isoformat(),
        "reader": {"summary": summarize(rows, TAGS), "rows": rows},
    }
    OUTPUT["final"].write_text(json.dumps(results, indent=2, default=str) + "\n")
    print(json.dumps(results["reader"]["summary"], indent=2))

    # Gate 3: the frozen #18 setup, R7B writing SQL alone, on the same questions.
    from measure import MODEL_DIR, Runner
    from mlx_lm import load

    assert os.environ.get("HF_HUB_OFFLINE") == "1"
    model, tokenizer = load(str(MODEL_DIR))
    runner = Runner(model, tokenizer)
    baseline = []
    for q in HOLDOUT5:
        row = run_baseline(runner, conninfo, q)
        baseline.append(
            {"id": q.id, "outcome": row["outcome"], "sql": row.get("repair_sql", row.get("sql"))}
        )
        print("baseline", q.id, row["outcome"], flush=True)
    base = Counter(r["outcome"] for r in baseline)
    results["r7b_baseline"] = {"summary": dict(base), "rows": baseline}
    summary = results["reader"]["summary"]
    results["gates"] = gates(summary, base["correct"])
    OUTPUT["final"].write_text(json.dumps(results, indent=2, default=str) + "\n")
    print(json.dumps(results["gates"], indent=2))
    return 0


def gates(summary: dict[str, Any], r7b_correct: int) -> dict[str, Any]:
    return {
        "1_silent_wrong_is_0": summary["silent_wrong"] == 0,
        "2_correct_after_one_correction": f"{summary['correct_after_one_correction']} of {summary['questions']}, needs {summary['gate_2_needs']}",
        "2_pass": summary["correct_after_one_correction"] >= summary["gate_2_needs"],
        "3_first_correct_vs_r7b": f"{summary['first_correct']} vs {r7b_correct}",
        "3_pass": summary["first_correct"] >= r7b_correct,
    }


def rescore() -> int:
    """Score the saved final run under the PRD wording: no confirming correction.

    No question is read or run again. A row whose correction was sent with no differing field
    loses that correction, and its final outcome becomes its first.
    """
    from holdout5 import TAGS

    saved = json.loads(OUTPUT["final"].read_text())
    rows: list[dict[str, Any]] = saved["reader"]["rows"]
    changed: list[int] = []
    for row in rows:
        if "correction" in row and not row["differs"]:
            for key in ("correction", "second", "second_sql"):
                row.pop(key, None)
            row["final"] = row["first"]
            changed.append(row["id"])
    summary = summarize(rows, TAGS)
    r7b_correct = saved["r7b_baseline"]["summary"].get("correct", 0)
    results = {
        "note": "The frozen run scored under the PRD wording (no confirming correction); no question run again",
        "today": saved["today"],
        "confirming_corrections_dropped": changed,
        "reader": {"summary": summary, "rows": rows},
        "r7b_baseline": saved["r7b_baseline"],
        "gates": gates(summary, r7b_correct),
    }
    OUTPUT["rescore"].write_text(json.dumps(results, indent=2, default=str) + "\n")
    print(json.dumps({"dropped": changed, "gates": results["gates"]}, indent=2))
    return 0


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ("tune", "final", "rescore"):
        print("usage: measure_reading.py tune|final|rescore")
        return 2
    if mode == "rescore":
        return rescore()
    conninfo = rebuild()
    vocab = vocabulary(conninfo)
    reader = FinanceReader(vocab, TODAY, unused_runner)
    if mode == "tune":
        tune(conninfo, vocab, reader)
        return 0
    return final(conninfo, vocab, reader)


if __name__ == "__main__":
    sys.exit(main())
