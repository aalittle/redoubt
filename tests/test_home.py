"""The figures about this month that the letter is written from, and its chart."""

from datetime import date
from decimal import Decimal

from household_finance.flags import EXPECTED, MONTHLY, TWICE
from household_finance.home import MonthFigures, marks, totals
from household_finance.left_out import LEFT_OUT
from household_finance.money_question import MONEY_IN
from household_finance.reading import FinanceReader, SetAside, Vocabulary

from redoubt.surface import Buildup
from redoubt.tools import Table, ToolResult

TODAY = date(2026, 12, 23)


def unused(_: str) -> ToolResult:
    raise AssertionError("this test runs no SQL")


def home(
    categories: tuple[str, ...] = ("Groceries", "Income", "Travel"),
    set_aside: tuple[SetAside, ...] = (),
) -> MonthFigures:
    names = (["LOBLAWS"], list(categories), ["Visa"], ["Card payments"])
    vocab = Vocabulary.from_names(*names, set_aside)
    return MonthFigures(FinanceReader(vocab, TODAY, unused), TODAY)


def rows(*pairs: tuple[str | None, str]) -> ToolResult:
    return ToolResult(data={}, row_count=len(pairs), table=Table(("name", "total"), pairs))


MONTHS = rows(
    ("2026-08", "50.00"),  # the first month there is: it may have begun part way through
    ("2026-09", "1000.00"),
    ("2026-10", "1100.00"),
    ("2026-11", "1500.00"),
    ("2026-12", "900.00"),
)
NO_FLAGS = {
    TWICE: rows(),
    MONTHLY: rows(),
    EXPECTED: rows(),
    LEFT_OUT: rows(("0", "0")),
    MONEY_IN: rows(),
}


def by_month(found: ToolResult) -> dict[str | None, Decimal]:
    return totals(found) or {}


def test_a_usual_month_leaves_out_this_one_and_the_first_one() -> None:
    assert home().full_months(by_month(MONTHS)) == ["2026-09", "2026-10", "2026-11"]


def test_a_month_with_no_rows_between_two_others_counts_as_nothing_spent() -> None:
    gap = rows(("2026-07", "10"), ("2026-08", "300"), ("2026-11", "300"), ("2026-12", "5"))
    full = home().full_months(by_month(gap))
    assert full == ["2026-08", "2026-09", "2026-10", "2026-11"]


def test_what_was_left_out_of_some_months_is_said_beside_their_total() -> None:
    def gone(month: str, category: str | None, amount: str) -> SetAside:
        return SetAside(
            date.fromisoformat(f"{month}-15"),
            "LOBLAWS",
            category,
            "Visa",
            "posted",
            Decimal(amount),
        )

    figures = home(
        set_aside=(
            gone("2026-12", "Groceries", "-500"),
            gone("2026-12", "Travel", "-70"),
            gone("2026-10", None, "-30"),
        )
    )
    # Travel is in no monthly figure, so this one didn't lose it.
    assert figures.aside(["2026-12"]) == ". Without 1 purchase you left out, $500.00 in all"
    assert figures.aside(["2026-12"], []) == ". Without 2 purchases you left out, $570.00 in all"
    assert figures.aside(["2026-09", "2026-10"]).endswith("$30.00 in all")
    assert figures.aside(["2026-11"]) == ""


# --- the month day by day ---


def days(*pairs: tuple[str, str]) -> ToolResult:
    return rows(*pairs)


# Three full months: 1000, 1100 and 1500 in all, with 400, 500 and 900 of it by the 10th.
BY_DATE = days(
    ("2026-09-10", "400"),
    ("2026-09-30", "600"),
    ("2026-10-02", "500"),
    ("2026-10-31", "600"),
    ("2026-11-10", "900"),
    ("2026-11-20", "600"),
    ("2026-12-03", "700"),
    ("2026-12-10", "200"),
)


def chart(months: ToolResult, by_day: ToolResult) -> Buildup:
    figures = home()
    found = figures.day_by_day(by_month(by_day), figures.full_months(by_month(months)))
    assert found is not None
    return figures.buildup("December, day by day", found)


def test_the_month_so_far_is_set_against_the_same_day_of_a_usual_month() -> None:
    found = chart(MONTHS, BY_DATE)
    # It stops at the last day with a purchase, which is not today.
    assert [p.label for p in found.so_far][-1] == "December 10" and len(found.usual) == 31
    assert found.so_far[4].value == "$700.00"  # nothing on the 5th, so what there was before
    assert found.usual[9].value == "$600.00" and found.usual[-1].value == "$1,200.00"
    assert (found.spread[9].low, found.spread[9].high) == (400, 900)


def test_three_months_give_a_line_and_no_finish() -> None:
    found = chart(MONTHS, BY_DATE)
    assert found.ends == [] and "needs 6 full months" in found.note
    assert home().finish_limit(found) is None


def test_the_finish_is_a_range_and_says_how_often_it_came_true() -> None:
    names = [f"2026-{n:02d}" for n in range(4, 13)]  # April is the first, so it is not compared
    after = dict(zip(names[:-1], (0, 100, 200, 300, 150, 250, 180, 900), strict=True))
    by_day = [(f"{m}-05", "1000") for m in names] + [(f"{m}-25", str(after[m])) for m in after]
    months = [(m, str(1000 + after.get(m, 0))) for m in names]
    found = chart(rows(*months), days(*by_day))
    assert [end.value for end in found.ends] == ["$1,100", "$1,900"]
    # November is the only one with six months before it. It added more than any of them.
    assert found.note == (
        "If the rest of December goes like a past month, it finishes between $1,100 and $1,900."
        " Worked out the same way on day 5, that came true in 0 of 1 past month."
    )
    assert found.marks[-1].size >= found.ends[1].size
    assert "knows nothing of what you plan" in (home().finish_limit(found) or "")


def test_a_low_end_under_the_total_so_far_says_why() -> None:
    names = [f"2026-{n:02d}" for n in range(5, 13)]
    by_day = [(f"{m}-05", "1000") for m in names] + [(f"{m}-25", "50") for m in names[1:-1]]
    by_day[-1] = ("2026-11-25", "-30.50")
    found = chart(rows(*((m, "1000") for m in names)), days(*by_day))
    assert [end.value for end in found.ends] == ["$969", "$1,050"]
    assert "because refunds can still come in" in found.note
    assert "too few months yet" in found.note  # six, so none has six before it


def test_a_month_with_nothing_in_it_yet_has_no_chart() -> None:
    figures = home()
    nothing_yet = by_month(days(("2026-10-02", "500")))  # none in December
    assert figures.day_by_day(nothing_yet, figures.full_months(by_month(MONTHS))) is None


def test_a_scale_has_a_few_round_amounts_and_reaches_the_top() -> None:
    assert marks(Decimal("5351.20")) == [2000, 4000, 6000]
    assert marks(Decimal(5000)) == [1000, 2000, 3000, 4000, 5000]
    assert marks(Decimal(0)) == [1]
