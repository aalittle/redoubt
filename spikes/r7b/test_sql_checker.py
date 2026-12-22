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


def rules(sql: str) -> list[str]:
    return [flag.rule for flag in check(sql)]


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT SUM(spend) FROM {T} WHERE month = '2026-10-31'",
        f"SELECT SUM(spend) FROM {T} WHERE quarter IN ('2026-Q3', 'Q4 2026')",
        f"SELECT SUM(spend) FROM {T} WHERE '2026/08' = month",
    ],
)
def test_bad_period_format_is_flagged(sql: str) -> None:
    assert rules(sql) == ["bad_period_format"]


def test_good_period_formats_are_fine() -> None:
    sql = (
        f"SELECT SUM(spend) FROM {T} WHERE month >= '2026-06' AND quarter = '2026-Q3'"
        " AND posted_on = '2026-10-31'"
    )
    assert rules(sql) == []


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT SUM(spend) FROM {T} WHERE month = '2026-09' AND month = '2026-08'",
        f"SELECT SUM(spend) FROM {T} WHERE (category = 'Gas' AND year = 2026)"
        " AND category = 'Dining'",
    ],
)
def test_impossible_condition_is_flagged(sql: str) -> None:
    assert rules(sql) == ["impossible_condition"]


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT SUM(spend) FROM {T} WHERE month = '2026-09' OR month = '2026-08'",
        f"SELECT SUM(spend) FROM {T} WHERE category = 'Gas' AND month = '2026-08'",
        f"SELECT SUM(spend) FROM {T} WHERE month = '2026-08' AND month = '2026-08'",
    ],
)
def test_possible_conditions_are_fine(sql: str) -> None:
    assert rules(sql) == []


def test_duplicate_columns_are_flagged() -> None:
    sql = f"SELECT month, SUM(spend) AS total, COUNT(*) AS total FROM {T} GROUP BY month"
    assert rules(sql) == ["duplicate_columns"]


def test_distinct_columns_are_fine() -> None:
    sql = f"SELECT month, SUM(spend) AS total, COUNT(*) AS n FROM {T} GROUP BY month"
    assert rules(sql) == []


def test_sql_that_does_not_parse_is_left_to_postgres() -> None:
    assert rules("SELEC nonsense FROM (") == []


def test_same_expression_twice_is_flagged() -> None:
    sql = f"SELECT SUM(spend) AS tim, SUM(spend) AS starbucks FROM {T} WHERE year = 2026"
    assert rules(sql) == ["same_expression_twice"]


def test_different_expressions_are_fine() -> None:
    sql = (
        f"SELECT month, SUM(CASE WHEN merchant = 'A' THEN spend ELSE 0 END) AS a,"
        f" SUM(CASE WHEN merchant = 'B' THEN spend ELSE 0 END) AS b FROM {T} GROUP BY month"
    )
    assert rules(sql) == []
