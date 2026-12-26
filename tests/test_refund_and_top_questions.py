"""Fourteen questions about refunds and the largest categories, written by a separate author who had
not seen the reader (#122). docs/evals.md has the result.

They have been read since, so a better score on them now says little. This keeps the ones that were
right from going wrong again.
"""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from household_finance.demo import load_demo
from household_finance.evals import suites
from household_finance.evals.scoring import matches
from household_finance.generator.household import DEFAULT_SEED, EVAL_TODAY, build_clean
from household_finance.importer import normalize
from household_finance.spend import build_pack

from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings

QUESTIONS = Path(suites.__file__).with_name("refund_and_top_questions.json")
RIGHT = {1, 3, 4, 7, 8, 10, 11, 14}  # in the first run


def right(settings: DbSettings) -> set[int]:
    questions: list[dict[str, Any]] = json.loads(QUESTIONS.read_text())
    reader = build_pack(settings, today=lambda: EVAL_TODAY).agents[0].reader
    assert reader is not None
    found: set[int] = set()
    for question in questions:
        reading = reader.read(question["text"], {})
        table = None if reading.sql is None else reader.run(reading.sql).table
        # The saved rows, not gold_sql: that reads the same view, and would be wrong along with it.
        if table is not None and matches(question["gold_rows"], table.rows):
            found.add(question["id"])
    return found


@pytest.mark.parametrize("unfiled", [False, True])
def test_interest_is_no_refund_and_no_category_is_no_category(
    built_settings: DbSettings, unfiled: bool
) -> None:
    rows = build_clean(DEFAULT_SEED, EVAL_TODAY)
    with built_settings.connect(APP_ROLE) as conn:
        load_demo(conn, [replace(row, description=normalize(row.description)) for row in rows])
        if unfiled:  # a purchase with no category that is larger than any category's month
            conn.execute(
                "insert into txn (account_id, import_batch, posted_on, amount_cents, status,"
                " raw_description, norm_description, dedupe_key)"
                " select account_id, import_batch, posted_on, -5000000, 'posted', 'LARGE', 'LARGE',"
                " 'large ' || posted_on from (select distinct on (posted_on) * from txn"
                " where extract(day from posted_on) = 15) as t"
            )
    assert right(built_settings) >= RIGHT
