"""The Trends screen, and when it may say that something changed."""

import json
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from household_finance.demo import load_demo
from household_finance.generator.household import DEFAULT_SEED, build_clean
from household_finance.home import BY_MONTH
from household_finance.reading import FinanceReader, Vocabulary, months_back
from household_finance.spend import build_pack
from household_finance.trend import change, compared
from household_finance.year import UNFILED, YearScreen

from redoubt.ask import Caller
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.screens import open_rows, open_screen
from redoubt.surface import Lines, ScreenView, Series, screen_json
from redoubt.tools import Table, ToolResult

TODAY = date(2026, 12, 23)
MONTHS = months_back(TODAY, 14)
CALLER = Caller(uuid4(), "owner", "web", uuid4())


# --- the test for a change ---


def households(count: int) -> list[dict[str, list[Decimal]]]:
    """Twelve full months of each category, in made-up households where nothing changes."""
    full = MONTHS[1:-1]
    found: list[dict[str, list[Decimal]]] = []
    for seed in range(count):
        totals: defaultdict[str, defaultdict[str, Decimal]] = defaultdict(
            lambda: defaultdict(Decimal)
        )
        for row in build_clean(seed, TODAY):
            if row.category is not None and row.category != "Income":
                month = f"{row.posted_on:%Y-%m}"
                totals[row.category][month] -= Decimal(row.amount_cents) / 100
        found.append({name: [by[month] for month in full] for name, by in totals.items()})
    return found


def test_it_seldom_names_a_change_where_there_is_none_and_finds_big_ones() -> None:
    """docs/evals.md has these numbers."""
    alarms = found = tried = 0
    for household in households(300):
        alarms += any(change(values).real for values in household.values())
        for name in ("Groceries", "Dining", "Shopping", "Gas"):
            values = household[name]
            doubled = [*values[:6], *(2 * value for value in values[6:])]
            found += change(doubled).real
            tried += 1
    assert alarms <= 9  # of 300
    assert found / tried > 0.4


def test_the_spread_is_measured_inside_each_half() -> None:
    low, high = [Decimal(n) for n in (100, 110, 90, 100, 110, 90)], Decimal(200)
    assert change([*low, *(value + high for value in low)]).real
    assert not change([*low, *low]).real
    # A flat bill that went up on the first of the second half: no spread at all.
    assert change([Decimal(50)] * 6 + [Decimal(55)] * 6).real
    assert not change([Decimal(50)] * 12).real


def test_two_equal_halves_of_enough_months() -> None:
    names = [str(n) for n in range(13)]
    assert compared(names[:9]) == ()
    assert compared(names[:11]) == names[1:11]
    assert compared(names) == names[1:]


# --- what the screen says ---


def table(*rows: tuple[str | None, ...]) -> ToolResult:
    columns = tuple(f"c{n}" for n in range(len(rows[0]) if rows else 2))
    return ToolResult(data={}, row_count=len(rows), table=Table(columns, rows))


def unused(_: str) -> ToolResult:
    raise AssertionError("this test runs no SQL")


def year(*categories: str, left_out: tuple[str, ...] = ()) -> YearScreen:
    vocab = Vocabulary.from_names(["LOBLAWS"], list(categories), ["Visa"], list(left_out))
    return YearScreen(FinanceReader(vocab, TODAY, unused), TODAY, unused)


FLAT = [100, 110, 90, 100, 110, 90, 105, 95, 100, 110, 90, 100]
RISEN = [100, 110, 90, 100, 110, 90, 305, 295, 300, 310, 290, 300]


def drawn(
    by_category: dict[str, list[int] | None], unfiled: ToolResult | None = None, months: int = 14
) -> ScreenView:
    """The last value is November. October 2025 has data, so all twelve before December are full."""
    screen = year(*by_category)
    use = MONTHS[-months:]
    answers: dict[str, ToolResult | None] = {
        BY_MONTH: table(*((month, "1000") for month in use)),
        UNFILED: table() if unfiled is None else unfiled,
    }
    ids = [q.id for q in screen.questions() if q.id not in answers]
    for name, values in zip(ids, by_category.values(), strict=True):
        amounts = None if values is None else zip(MONTHS[1:-1], values, strict=True)
        answers[name] = None if amounts is None else table(*((m, str(v)) for m, v in amounts))
    view = screen.draw(answers)
    json.dumps(screen_json(view, screen.questions()))  # every number names a question
    return view


def notes(view: ScreenView) -> dict[str, str]:
    (block,) = [b for b in view.blocks if isinstance(b, Lines)]
    return {line.label: line.note for line in block.lines}


def test_a_real_change_gets_one_sentence_and_the_rest_get_none() -> None:
    view = drawn({"Dining": RISEN, "Gas": FLAT})
    assert notes(view) == {
        "Dining": "Up $200.00 a month: $300.00 on average from June 2026 to November 2026, and"
        " $100.00 in the 6 months before.",
        "Gas": "",
    }
    assert view.summary == "Changed by more than chance in the last 6 months: Dining."
    fell = drawn({"Dining": RISEN[::-1]})
    assert notes(fell)["Dining"].startswith("Down $200.00 a month")


def test_with_nothing_real_to_report_it_says_so() -> None:
    view = drawn({"Dining": FLAT, "Gas": FLAT})
    assert view.summary == "No category changed by more than chance in the last 6 months."


def test_a_change_that_what_is_not_filed_could_undo_is_not_claimed() -> None:
    early = MONTHS[1:7]
    # $200 a month before the rise has no category, and could be dining.
    for suggested in (None, "Dining"):
        view = drawn({"Dining": RISEN}, table(*((m, suggested, "200") for m in early)))
        assert notes(view) == {"Dining": ""} and "Can't tell for Dining" in view.summary
    # Suggested for another category, or in the months that are already higher, it can't.
    view = drawn({"Dining": RISEN, "Gas": FLAT}, table(*((m, "Gas", "200") for m in early)))
    assert notes(view)["Dining"]
    assert notes(drawn({"Dining": RISEN}, table((MONTHS[-2], None, "200"))))["Dining"]


def test_a_line_that_could_not_be_read_is_not_drawn_as_nothing_spent() -> None:
    view = drawn({"Dining": None, "Gas": FLAT})
    assert list(notes(view)) == ["Gas"] and "Can't tell for Dining" in view.summary


def test_every_point_names_its_year_and_the_unfinished_month_is_marked() -> None:
    view = drawn({"Gas": FLAT})
    (chart,) = [b for b in view.blocks if isinstance(b, Series)]
    assert [p.label for p in chart.points][:: len(chart.points) - 1] == [
        "December 2025",
        "December 2026",
    ]
    assert len(chart.points) == 13
    assert [p.unfinished for p in chart.points] == [False] * 12 + [True]
    assert view.headline == "You spent $12,000.00 in the last 12 full months"


def test_too_few_months_claim_no_change() -> None:
    view = drawn({"Dining": RISEN}, months=8)
    assert notes(view) == {"Dining": ""} and "needs 10 full months" in view.summary


def test_what_is_not_spending_has_no_line() -> None:
    screen = year("Income", "Card payments", "Gas", left_out=("Card payments",))
    assert screen.categories == ["Gas"]


# --- against Postgres ---


def test_each_line_adds_up_from_the_rows_behind_it(
    built_settings: DbSettings, tmp_path: Path
) -> None:
    with built_settings.connect(APP_ROLE) as conn:
        load_demo(conn, build_clean(DEFAULT_SEED, TODAY))
    surface = build_pack(built_settings, today=lambda: TODAY).surface
    assert surface is not None
    screen = surface.screens[0]
    shown = open_screen(screen, "household_finance", tmp_path, caller=CALLER)
    assert shown["error"] is None and not any(q["error"] for q in shown["questions"])
    (block,) = [b for b in shown["view"]["blocks"] if b["type"] == "lines"]
    line = next(one for one in block["lines"] if one["label"] == "Dining")
    behind = open_rows(screen, "household_finance", line["question"], tmp_path, caller=CALLER)
    assert behind is not None and behind["error"] is None and not behind["truncated"]
    counted: defaultdict[str, Decimal] = defaultdict(Decimal)
    for row in behind["table"]["rows"]:
        assert row[2] == "Dining"
        counted[row[0][:7]] += Decimal(row[-1])
    assert [p["value"] for p in line["points"]] == [f"${counted[m]:,.2f}" for m in MONTHS[1:]]


def test_the_wrong_number_of_months_is_refused() -> None:
    for size in (3, 5):
        with pytest.raises(ValueError, match="two halves"):
            change([Decimal(1)] * size)
