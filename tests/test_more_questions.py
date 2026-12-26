"""Differences, shares, what was left over, some days and amounts, read from a question (ADR 0061).

The last tests need Postgres. The 40 questions there were written by an author who had not seen the
reader (#173). They have been read since, so they only keep what is right from going wrong.
"""

import json
from collections.abc import Iterator, Mapping
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from household_finance.demo import load_demo
from household_finance.evals import suites
from household_finance.evals.scoring import matches
from household_finance.generator.household import DEFAULT_SEED, EVAL_TODAY, build_clean
from household_finance.importer import normalize
from household_finance.reading import FinanceReader, FinanceReading, SetAside, Vocabulary
from household_finance.spend import build_pack

from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.reading import CorrectionError, Reading
from redoubt.tools import ToolResult

TODAY = date(2026, 11, 4)  # a Wednesday
VOCAB = Vocabulary.from_names(
    descriptions=["LOBLAWS 1023", "SOBEYS #412", "STARBUCKS #7781", "COSTCO WHSE #1550"],
    categories=["Bars & Coffee", "Dining", "Gas", "Groceries", "Income", "Rent", "Savings"],
    accounts=["Everyday Chequing", "Travel Visa"],
    left_out=["Savings"],
)


def no_sql(sql: str) -> ToolResult:
    raise AssertionError(sql)


READER = FinanceReader(VOCAB, TODAY, no_sql)


def read(question: str, corrections: Mapping[str, str] | None = None) -> Reading:
    return READER.read(question, corrections or {})


def shown(question: str, corrections: Mapping[str, str] | None = None) -> dict[str, str]:
    reading = read(question, corrections)
    assert reading.sql is not None, (question, reading.missing)
    return {field.name: field.value for field in reading.fields}


@pytest.mark.parametrize(
    ("question", "this", "against"),
    [
        (
            "How much more did I spend on groceries than on dining last month?",
            {"categories": "Groceries", "months": "2026-10 (from 'last month')"},
            "Dining",
        ),
        # "Less" turns the two round, so that the answer is above zero when the person is right.
        (
            "How much less did I spend on groceries in October than in September?",
            {"categories": "Groceries", "months": "2026-09 (from 'in september')"},
            "2026-10",
        ),
        (
            "What's the difference between Bars & Coffee and dining in October?",
            {"categories": "Bars & Coffee"},
            "Dining",
        ),
        ("Did we spend more at Costco or Loblaws this year?", {"merchants": "costco"}, "loblaws"),
        ("Groceries at Costco vs dining at Costco", {"merchants": "costco"}, "Dining"),
        ("Groceries at Costco vs groceries at Sobeys", {"categories": "Groceries"}, "sobeys"),
        ("How much more on groceries than at Costco this year?", {"merchants": "any"}, "costco"),
        ("How much more did I spend this October than last October?", {}, "2025-10"),
        ("How much more on gas in October than the month before?", {}, "2026-09"),
        ("How did groceries in September compare to the same month last year?", {}, "2025-09"),
        (
            "How much did groceries go up from September to October?",
            {"months": "2026-10"},
            "2026-09",
        ),
        ("How much more this week than last week on gas?", {}, "2026-10-26 to 2026-11-01"),
        ("How much more did I get in refunds in October than September?", {}, "2026-09"),
    ],
)
def test_a_difference_says_both_sides(question: str, this: Mapping[str, str], against: str) -> None:
    fields = shown(question)
    assert fields["kind"].startswith("difference")
    assert fields["against"].startswith(against)
    for name, value in this.items():
        assert fields[name].startswith(value), name


@pytest.mark.parametrize(
    ("question", "names", "share_of"),
    [
        ("What percent of my spending was groceries in October?", "Groceries", "all spending"),
        ("What % of my income went to rent last month?", "Rent", "all income"),
        ("What share of dining was at Starbucks this year?", "Dining", "spending: Dining"),
        ("What percent of spending on dining was at Starbucks?", "Dining", "spending: Dining"),
        ("Percentage of spending on groceries last month", "Groceries", "all spending"),
        ("Rent as a percentage of income in October", "Rent", "all income"),
        ("Out of what I spent on dining, what percent was at Starbucks?", "Dining", "spending: D"),
        ("What percentage did rent make up of my total spending?", "Rent", "all spending"),
        ("What percent of my grocery purchases were over $100?", "Groceries", "spending: Groc"),
    ],
)
def test_a_share_says_what_it_is_a_share_of(question: str, names: str, share_of: str) -> None:
    fields = shown(question)
    assert fields["kind"].startswith("share") and fields["measure"].startswith("spending")
    assert fields["categories"] == names and fields["share_of"].startswith(share_of)


@pytest.mark.parametrize(
    "question",
    [
        "What was left over in October?",
        "How much did we save last month?",
        "What was my net income in October?",
        "How much more did I earn than I spent in October?",
        "What was income minus expenses last month?",
        "What's left of our pay from October after everything?",
    ],
)
def test_what_was_left_over_is_income_minus_spending(question: str) -> None:
    fields = shown(question)
    assert fields["kind"] == "left_over (income minus spending)"
    assert fields["months"].startswith("2026-10")
    assert "left out of totals: Savings" in fields["measure"]


@pytest.mark.parametrize(
    ("words", "days"),
    [
        ("last week", "2026-10-26 to 2026-11-01"),
        ("this week", "2026-11-02 to 2026-11-04"),
        ("last weekend", "2026-10-31 to 2026-11-01"),
        ("yesterday", "2026-11-03 to 2026-11-03"),
        ("in the past 10 days", "2026-10-26 to 2026-11-04"),
        ("over the last two weeks", "2026-10-22 to 2026-11-04"),
        ("since October 15", "2026-10-15 to 2026-11-04"),
        ("since September", "2026-09-01 to 2026-11-04"),
        ("since October 5 until October 12", "2026-10-05 to 2026-10-12"),
        ("since the start of 2026", "2026-01-01 to 2026-11-04"),
        ("since Monday", "2026-11-02 to 2026-11-04"),
        ("since November 10", "2025-11-10 to 2026-11-04"),  # the most recent one
        ("between Oct 3 and Oct 17", "2026-10-03 to 2026-10-17"),
        ("from October 3-17", "2026-10-03 to 2026-10-17"),
        ("from the 3rd to the 17th of October", "2026-10-03 to 2026-10-17"),
        ("from December 20 to January 5", "2025-12-20 to 2026-01-05"),
        ("from 2026-10-03 to 2026-10-17", "2026-10-03 to 2026-10-17"),
        ("on October 5, 2025", "2025-10-05 to 2025-10-05"),
        ("the week of October 15", "2026-10-12 to 2026-10-18"),
        ("in the first two weeks of October", "2026-10-01 to 2026-10-14"),
        ("in the last 10 days of September", "2026-09-21 to 2026-09-30"),
        ("in the second half of October", "2026-10-16 to 2026-10-31"),
    ],
)
def test_some_days_are_read_and_said(words: str, days: str) -> None:
    fields = shown(f"How much did I spend on groceries {words}?")
    assert fields["days"].startswith(f"{days} (from '") and fields["months"] == "not used"
    first, last = days.split(" to ")
    sql = read(f"How much did I spend on groceries {words}?").sql
    assert sql is not None and f"posted_on BETWEEN '{first}' AND '{last}'" in sql


@pytest.mark.parametrize(
    ("words", "least", "most"),
    [
        ("under $20", "none", "under 20"),
        ("less than 20 dollars", "none", "under 20"),
        ("over $20", "over 20", "none"),
        ("of at least $20", "over 19.99", "none"),
        ("of $20 or more", "over 19.99", "none"),
        ("of $20 or less", "none", "under 20.01"),
        ("up to $20", "none", "under 20.01"),
        ("between $20 and $50", "over 19.99", "under 50.01"),
        ("over $20 and under $50", "over 20", "under 50"),
    ],
)
def test_amounts(words: str, least: str, most: str) -> None:
    fields = shown(f"How many purchases {words} did I make in October?")
    assert (fields["min_amount"], fields["max_amount"]) == (least, most)
    assert fields["kind"].startswith("count") and fields["months"].startswith("2026-10")


@pytest.mark.parametrize(
    ("question", "why"),
    [
        # A name nobody knows, on either side, or anywhere in the question.
        ("How much more did I spend at Costco than at Wallmart?", "'wallmart'"),
        ("How much more on groceries at Wallmart than at Costco?", "'wallmart'"),
        ("What percent of my spending went to Wallmart?", "'wallmart'"),
        ("What percent of my grocery spending was at Wallmart?", "'wallmart'"),
        # Another question than one sum and another.
        ("How much more did I spend on dining than usual?", "comparisons"),
        ("How many more purchases in October than in September?", "comparisons"),
        ("How much more on dining in October than on gas in September?", "more than one way"),
        ("How much more on dining than groceries in October than September?", "comparisons"),
        ("Gas compared with last year", "two sides"),
        ("What percent of my spending on groceries was last month?", "what part"),
        ("What percent of dining and gas was dining?", "what part"),
        ("What percent of my income came from dining?", "part of the income"),
        ("What percent of my spending went to savings?", "left out of totals"),
        ("How much did I save on groceries?", "all income and spending"),
        ("What was left over each month this year?", "not for each"),
        ("What percent less did I spend on gas in October than September?", "change as a perc"),
        ("By what percent did groceries go up from September to October?", "change as a perc"),
        ("How much more did we save in October than September?", "can't be compared"),
        ("Did we spend more in October than we made in September?", "two periods"),
        ("What percent of my income did I save last month?", "percentage of what was left"),
        ("How much money do I have left?", "needs a period"),
        ("Leftover food spending in October", "'food'"),
        ("How much did I spend after my paycheque in October?", "income or spending"),
        ("Did we spend more on dining, groceries or gas in October?", "only two"),
        ("Compare groceries in July, August and September", "only two"),
        ("Did groceries go up more than dining from September to October?", "one change"),
        ("Which category went up the most from September to October?", "comparisons"),
        # One of two amounts, or a yes or no about a total.
        ("How many purchases under $20 or over $100 in October?", "one amount or another"),
        ("Have we spent less than $300 on groceries this month?", "yes or no"),
        # A second period.
        ("Groceries from September to October 15", "september"),
        ("Groceries between September 10 and yesterday", "yesterday"),
        ("Gas on October 3, 10 and 17", "and 17"),
        ("Gas on October 3 and October 10", "october 10"),
        ("Gas on October 5 last year", "year"),
        ("Gas last week and the week before", "week"),
        # Days that can't be, or that nothing says where they end.
        ("Groceries on February 30", "february 30"),
        ("Groceries after October 5", "october 5"),
        ("Groceries before October 5", "october 5"),
        ("Groceries on the 5th", "the 5th"),
        ("Dining on Fridays", "fridays"),
        ("Dining per week in October", "week"),
        ("Dining from janurary to June", "'janurary'"),
        # What hasn't happened, or was not asked for as a figure.
        ("How much on groceries next month?", "next month"),
        ("Should we cancel Starbucks?", "should"),
        ("When did I last buy gas?", "when did"),
        ("How much did my husband spend last month?", "no category"),
    ],
)
def test_what_could_be_misread_is_declined(question: str, why: str) -> None:
    reading = read(question)
    assert reading.sql is None and why in "; ".join(reading.missing)


def test_what_a_two_sided_question_leaves_out_is_left_out_of_both() -> None:
    more = shown("How much more did we spend in October than September not including rent?")
    assert more["excluded_categories"] == "Rent" and more["categories"] == "any"
    share = shown("What percent of my spending was groceries not including Costco in October?")
    assert share["excluded_merchants"] == "costco whse" and share["merchants"] == "any"


def test_all_spending_in_a_period_needs_no_other_word() -> None:
    assert shown("How much did I spend last month?")["months"].startswith("2026-10")
    assert read("How much did I spend?").sql is None  # it may have been cut short
    assert read("How much did I spend at Zellers last month?").sql is None


def test_the_new_fields_can_be_corrected() -> None:
    question = "How much more did I spend on groceries than dining in October?"
    assert shown(question, {"against": "Gas"})["against"] == "Gas"
    assert shown(question, {"against": "2026-09"})["against"] == "2026-09"
    assert shown(question, {"against": "2026-10-01..2026-10-05"})["against"].startswith(
        "2026-10-01"
    )
    assert shown(question, {"kind": "total"})["against"] == "not used"
    assert shown("Groceries", {"kind": "difference", "against": "costco whse"})["against"]
    assert "compare with" in read("Groceries", {"kind": "difference"}).missing[0]
    assert shown("Groceries", {"kind": "share"})["share_of"] == "all spending"
    # Days take the place of months, and months of days.
    assert shown("Groceries in October", {"days": "2026-10-05"})["months"] == "not used"
    assert shown("Groceries last week", {"months": "2026-09"})["days"] == "not used"
    assert shown("Groceries on the 5th", {"days": "2026-10-05"})["days"].startswith("2026-10-05")
    for field, value in [
        ("against", "Nope"),
        ("days", "2026-02-30"),
        ("days", "2026-10-05..2026-10-01"),
        ("share_of", "groceries"),
        ("against", ","),
    ]:
        with pytest.raises(CorrectionError):
            read(question, {field: value})
    share = {"kind": "share", "share_of": "merchants"}
    assert "needs their names" in read("Groceries", share).missing[0]
    for kind in ("share", "left_over"):
        fixed = {"kind": kind, "measure": "refunds"}
        assert "set measure to spend" in read("October", fixed).missing[0]
    with pytest.raises(CorrectionError, match="not used"):
        read("Groceries", {"against": "Dining"})


def test_what_is_left_out_is_said_for_either_side() -> None:
    row = SetAside(date(2026, 9, 9), "LOBLAWS 1023", "Dining", "Travel Visa", "posted", Decimal(-9))
    reader = FinanceReader(replace(VOCAB, set_aside=(row,)), TODAY, no_sql)

    def measure(question: str) -> str:
        return {f.name: f.value for f in reader.read(question, {}).fields}["measure"]

    assert "you left out" in measure("How much more on groceries than dining in September?")
    assert "you left out" in measure("What percent of spending was groceries in September?")
    assert "you left out" in measure("What was left over in September?")
    assert "you left out" in measure("Dining from September 9 to September 10")
    assert "you left out" not in measure("Dining from September 10 to September 11")
    assert "you left out" not in measure("Dining under $5 in September")


# ---- on the demo household ---------------------------------------------------------------------

QUESTIONS = Path(suites.__file__).with_name("two_totals_and_dates_questions.json")


@pytest.fixture
def reader(built_settings: DbSettings) -> Iterator[FinanceReader]:
    rows = build_clean(DEFAULT_SEED, EVAL_TODAY)
    with built_settings.connect(APP_ROLE) as conn:
        load_demo(conn, [replace(row, description=normalize(row.description)) for row in rows])
    found = build_pack(built_settings, today=lambda: EVAL_TODAY).agents[0].reader
    assert isinstance(found, FinanceReader)
    yield found


def rows_of(reader: FinanceReader, sql: str | None) -> list[tuple[str | None, ...]]:
    assert sql is not None
    table = reader.run(sql).table
    assert table is not None
    return [tuple(row) for row in table.rows]


def test_the_40_questions(reader: FinanceReader) -> None:
    questions: list[dict[str, Any]] = json.loads(QUESTIONS.read_text())
    wrong: list[str] = []
    right = 0
    for question in questions:
        sql = reader.read(question["text"], {}).sql
        if sql is None:
            right += question["gold_sql"] is None  # rightly declined
        elif question["gold_sql"] and matches(question["gold_rows"], rows_of(reader, sql)):
            right += 1
        else:
            wrong.append(question["text"])
    assert (wrong, right) == ([], 35)


def test_two_totals_agree_with_one_at_a_time_and_with_the_rows_behind(
    reader: FinanceReader,
) -> None:
    def total(**fields: Any) -> Decimal:
        ((found,),) = rows_of(reader, reader.stated(FinanceReading(**fields)).sql)
        return Decimal(found or 0)

    def answer(question: str) -> list[Decimal]:
        (row,) = rows_of(reader, reader.read(question, {}).sql)
        return [Decimal(cell or 0) for cell in row]

    def behind(question: str) -> Decimal:
        rows = rows_of(reader, reader.rows_sql(reader.structured(question, {})))
        return sum((Decimal(row[-1] or 0) for row in rows), Decimal(0))

    october, september = ["2026-10"], ["2026-09"]
    groceries = total(categories=["Groceries"], months=october)
    dining = total(categories=["Dining"], months=october)
    spent, earned = total(months=october), total(months=october, measure="income")
    assert groceries and dining and earned

    more = "How much more on groceries than dining in October?"
    assert answer(more) == [groceries - dining, groceries, dining]
    assert behind(more) == groceries + dining
    before = total(categories=["Dining"], months=september)
    assert answer("Dining in October vs September") == [dining - before, dining, before]

    share = "What percent of my spending in October was groceries?"
    percent = round(100 * groceries / spent, 1)
    assert answer(share) == [percent, groceries, spent] and behind(share) == groceries
    income = "What percent of my income went to groceries in October?"
    assert answer(income)[1:] == [groceries, earned]

    left = "What was left over in October?"
    assert answer(left) == [earned - spent, earned, spent] and behind(left) == earned + spent

    halves = [
        answer(f"How much did I spend in total in the {half} half of October?")[0]
        for half in ("first", "second")
    ]
    assert sum(halves) == spent
    small, large = (
        answer(f"How much did purchases {words} come to in total in October?")[0]
        for words in ("under $50", "of $50 or more")
    )
    bought = rows_of(
        reader, "SELECT SUM(spend) FROM ask.transactions WHERE spend > 0 AND month = '2026-10'"
    )
    assert small and large and small + large == Decimal(bought[0][0] or 0)
