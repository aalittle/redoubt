# ruff: noqa: E501
"""The #57 reader, router and meaning check. Each case fails if the code it covers is removed.

Run with: uv run pytest spikes/r7b/test_reading57.py --rootdir spikes/r7b
"""

from datetime import date

import pytest
from data import build_rows
from pack_vocab import CATEGORY_WORDS, MERCHANT_WORDS, STOPWORDS
from reading import Reading, Vocabulary, read_period, read_question, read_status
from route57 import kind_from_words, meaning_check, template_sql

TODAY = date(2026, 11, 2)
ROWS = build_rows()
VOCAB = Vocabulary(
    descriptions=tuple(sorted({r.description for r in ROWS})),
    categories=tuple(sorted({r.category for r in ROWS if r.category})),
    accounts=tuple(sorted({r.account for r in ROWS})),
    category_words=CATEGORY_WORDS,
    merchant_words=MERCHANT_WORDS,
    stopwords=STOPWORDS,
)


def months(question: str) -> list[str] | None:
    return read_period(question, TODAY)[0]


def span(first: str, last: str) -> list[str]:
    y1, m1 = map(int, first.split("-"))
    y2, m2 = map(int, last.split("-"))
    out = []
    while (y1, m1) <= (y2, m2):
        out.append(f"{y1:04d}-{m1:02d}")
        y1, m1 = (y1 + 1, 1) if m1 == 12 else (y1, m1 + 1)
    return out


# Every period phrase in the 42 known questions.
@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("groceries in Q3 2026?", span("2026-07", "2026-09")),
        ("dining last month?", ["2026-10"]),
        ("gas in December 2025?", ["2025-12"]),
        ("subscriptions in the last three months?", span("2026-08", "2026-10")),
        ("fill up the car from june through august this year", span("2026-06", "2026-08")),
        ("Tim's or Starbucks so far this year?", span("2026-01", "2026-10")),
        ("left my chequing account this past September?", ["2026-09"]),
        (
            "average per month across August, September and October this year",
            span("2026-08", "2026-10"),
        ),
        ("dining totals for September 2026 and for October 2026?", ["2026-09", "2026-10"]),
        ("groceries in September than in August this year?", ["2026-08", "2026-09"]),
        ("my average grocery transaction in September 2026?", ["2026-09"]),
        ("largest single purchase in 2026", span("2026-01", "2026-10")),
        ("each category in Q1 2026", span("2026-01", "2026-03")),
        ("How many times did I go to Starbucks?", None),
        ("the first half of 2026", span("2026-01", "2026-06")),
        ("over the summer", span("2026-06", "2026-08")),
        ("Spotify last year", span("2025-01", "2025-12")),
        ("groceries through September", span("2026-01", "2026-09")),
        ("Netflix in November", ["2026-11"]),
        ("Netflix in December", ["2025-12"]),
        ("may I see dining", None),
    ],
)
def test_periods_are_read(question: str, expected: list[str] | None) -> None:
    assert months(question) == expected


@pytest.mark.parametrize(
    "question", ["dining since the holidays", "what did I spend recently", "last weekend"]
)
def test_periods_it_cannot_read_are_reported_not_guessed(question: str) -> None:
    found, _, unread = read_period(question, TODAY)
    assert found is None
    assert unread is not None


def test_names_resolve_to_exact_data_values() -> None:
    reading = read_question("How much have I paid Bell in 2026?", VOCAB, TODAY)
    assert reading.merchants == {"bell internet": ["BELL INTERNET"]}
    reading = read_question("Did I go to Tim's more than Starbucks?", VOCAB, TODAY)
    assert set(reading.merchants) == {"tim hortons", "starbucks"}
    reading = read_question("What did I spend on eating out?", VOCAB, TODAY)
    assert reading.categories == ["Dining"]


@pytest.mark.parametrize(
    "question", ["money into savings from chequing", "What did I put on my Visa card?"]
)
def test_common_words_are_not_read_as_merchants(question: str) -> None:
    assert read_question(question, VOCAB, TODAY).merchants == {}


def test_left_out_things_are_excluded_not_included() -> None:
    reading = read_question("Biggest purchase in 2026, leaving out rent?", VOCAB, TODAY)
    assert reading.excluded_categories == ["Rent"]
    assert reading.categories == []


@pytest.mark.parametrize(
    ("question", "status"),
    [
        ("dining, posted only", "posted"),
        ("how many are still pending", "pending"),
        ("dining", None),
    ],
)
def test_status_is_read(question: str, status: str | None) -> None:
    assert read_status(question) == status


@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("How many times did I go to Starbucks?", "count"),
        ("What was my average grocery transaction?", "average_item"),
        ("What does power cost me in a typical month?", "average_period"),
        ("Show my grocery total for each month", "per_period"),
        ("my top 3 places for dining", "top_n"),
        ("How much more did I spend in September than in August?", "compare"),
        ("What was my smallest grocery purchase?", "smallest_item"),
        ("What did I spend on dining?", "total"),
    ],
)
def test_kind_rules(question: str, kind: str) -> None:
    assert kind_from_words(question) == kind


@pytest.mark.parametrize("question", ["Show me Netflix", "Groceries in September 2026?"])
def test_kind_rules_stay_silent_without_a_cue(question: str) -> None:
    assert kind_from_words(question) is None


def reading(**fields: object) -> Reading:
    r = Reading(months=["2026-08"], kind="total")
    for name, value in fields.items():
        setattr(r, name, value)
    return r


def test_template_needs_something_to_filter_on() -> None:
    assert template_sql("How much did I pay toward my Visa?", reading())[0] is None
    sql, _ = template_sql("What was my total spending in August?", reading())
    assert sql is not None


@pytest.mark.parametrize(
    "question", ["Dining refunds in August?", "Dining over $50 in August?", "Dining income?"]
)
def test_template_steps_aside_for_words_it_cannot_handle(question: str) -> None:
    assert template_sql(question, reading(categories=["Dining"]))[0] is None


def test_count_template_counts_purchases_only() -> None:
    sql, _ = template_sql("How many dining charges?", reading(categories=["Dining"], kind="count"))
    assert sql is not None and "spend > 0" in sql


def test_left_out_category_keeps_uncategorized_rows() -> None:
    sql, _ = template_sql(
        "my spending, leaving out rent", reading(excluded_categories=["Rent"], kind="total")
    )
    assert sql is not None and "category IS NULL OR" in sql


def test_template_refuses_when_something_was_not_read() -> None:
    r = reading(categories=["Dining"], unresolved=["period 'since'"])
    assert template_sql("Dining since the holidays?", r)[0] is None


T = "ask.transactions"


def test_meaning_check_passes_sql_that_matches_the_reading() -> None:
    r = reading(categories=["Dining"], status="posted")
    sql = f"SELECT SUM(spend) FROM {T} WHERE category = 'Dining' AND month = '2026-08' AND status = 'posted'"
    assert meaning_check(sql, r) == []


@pytest.mark.parametrize(
    ("sql", "fields", "phrase"),
    [
        (
            f"SELECT SUM(spend) FROM {T} WHERE month = '2026-08'",
            {"categories": ["Dining"]},
            "category 'Dining'",
        ),
        (
            f"SELECT SUM(spend) FROM {T} WHERE category = 'Dining' AND month = '2026-07'",
            {"categories": ["Dining"]},
            "month 2026-07",
        ),
        (
            f"SELECT SUM(spend) FROM {T} WHERE category = 'Dining'",
            {"categories": ["Dining"]},
            "no date filter",
        ),
        (
            f"SELECT SUM(spend) FROM {T} WHERE category = 'Dining' AND month = '2026-08'",
            {"categories": ["Dining"], "status": "posted"},
            "posted",
        ),
        (
            f"SELECT SUM(spend) FROM {T} WHERE month = '2026-08'",
            {"excluded_categories": ["Rent"]},
            "leaves out Rent",
        ),
        (
            f"SELECT SUM(spend) FROM {T} WHERE month = '2026-08'",
            {"kind": "count"},
            "does not count",
        ),
        (
            f"SELECT SUM(spend) FROM {T} WHERE month = '2026-08'",
            {"kind": "per_period"},
            "no GROUP BY",
        ),
        (
            f"SELECT SUM(spend) FROM {T} WHERE month = '2026-08'",
            {"kind": "average_item"},
            "does not average",
        ),
        (
            f"SELECT SUM(spend) FROM {T} WHERE month = '2026-08'",
            {"merchants": {"bell internet": ["BELL INTERNET"]}},
            "BELL INTERNET",
        ),
    ],
)
def test_meaning_check_flags_each_mismatch(
    sql: str, fields: dict[str, object], phrase: str
) -> None:
    problems = meaning_check(sql, reading(**fields))
    assert any(phrase in p for p in problems), problems
