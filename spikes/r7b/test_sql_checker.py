"""Each rule gets a bad query it must catch and a good one it must leave alone.

Run with: uv run pytest spikes/r7b/test_sql_checker.py
"""

import pytest
from sql_checker import check

T = "ask.transactions"


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT COUNT(*) FROM {T} WHERE description ILIKE 'starbucks'",
        f"SELECT SUM(spend) FROM {T} WHERE category = 'Dining' AND description ILIKE 'TIM HORTONS'",
    ],
)
def test_ilike_without_wildcard_on_merchant_text_is_flagged(sql: str) -> None:
    assert [flag.rule for flag in check(sql)] == ["ilike_without_wildcard"]


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT COUNT(*) FROM {T} WHERE description ILIKE '%starbucks%'",
        f"SELECT SUM(spend) FROM {T} WHERE category ILIKE 'Gas'",  # R7B wrote this on Q202
    ],
)
def test_ilike_with_wildcard_or_on_category_is_fine(sql: str) -> None:
    assert check(sql) == []
