"""The letter: its figures come from rows, and each level that opens adds up to the one above."""

import json
from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from household_finance.demo import load_demo
from household_finance.explain import category_question
from household_finance.flags import EXPECTED, MONTHLY, TWICE
from household_finance.generator.household import DEFAULT_SEED, build_clean
from household_finance.home import BY_DAY, BY_MONTH, THIS_MONTH, UNFILED
from household_finance.left_out import COUNT_AGAIN, LEAVE_OUT, LEFT_OUT
from household_finance.letter import (
    BY_NOW,
    HOW_OFTEN,
    NO_CATEGORY_PICK,
    OVER,
    TOTAL,
    YEAR,
    LetterScreen,
    StoresLook,
)
from household_finance.money_question import MONEY_IN
from household_finance.screens import ExpectedForm, PurchaseTotalsForm
from household_finance.spend import build_pack
from test_home import NO_FLAGS, home
from test_unusual import PAIR
from test_year import FLAT, RISEN, households, table, unused
from test_year import MONTHS as YEAR_MONTHS

from redoubt.ask import Caller
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.screens import open_rows, open_screen
from redoubt.surface import (
    Buildup,
    Line,
    Lines,
    Listing,
    Notices,
    Paragraph,
    QueueLink,
    Screen,
    ScreenView,
    screen_json,
)
from redoubt.tools import ToolResult
from redoubt.trace import ModelCall, read_trace

TODAY = date(2026, 12, 23)
CALLER = Caller(uuid4(), "owner", "web", uuid4())
PACK = "household_finance"

# September to November are full. By the 10th they had come to 300, 400 and 500, and December to
# 900. August is the first month there is, so it may have begun part way through.
MONTHS = table(
    ("2026-08", "50"),
    ("2026-09", "1000"),
    ("2026-10", "1100"),
    ("2026-11", "1500"),
    ("2026-12", "900"),
)
DAYS = table(
    ("2026-08-30", "50"),
    ("2026-09-04", "300"),
    ("2026-09-20", "700"),
    ("2026-10-10", "400"),
    ("2026-10-11", "700"),
    ("2026-11-01", "500"),
    ("2026-11-30", "1000"),
    ("2026-12-02", "100"),
    ("2026-12-10", "800"),
)
CATEGORIES = table((None, "80"), ("Dining", "20"), ("Groceries", "800"))


PENCIL = table((None, "30"), ("Dining", "45"), ("Income", "5"))
BY_THEN = table((None, "80", "0"), ("Dining", "20", "300"), ("Groceries", "800", "900"))


def answered(**changed: ToolResult | None) -> dict[str, ToolResult | None]:
    answers = {BY_MONTH: MONTHS, BY_DAY: DAYS, THIS_MONTH: CATEGORIES, BY_NOW: BY_THEN}
    answers = {**answers, UNFILED: PENCIL, **NO_FLAGS}
    # The year is not what most of these are about.
    unread = {q.id: None for q in letter().questions() if q.id not in answers}
    return {**unread, **answers, **changed}


def letter() -> LetterScreen:
    return LetterScreen(home(("Dining", "Groceries", "Income", "Travel")), unused)


def written(screen: Screen, answers: dict[str, ToolResult | None]) -> ScreenView:
    view = screen.draw(answers)
    json.dumps(screen_json(view, [*screen.questions(), *view.behind]))  # or a number has no source
    return view


def words(view: ScreenView) -> list[str]:
    return [
        " ".join(
            filter(
                None,
                [block.start, "".join(p if isinstance(p, str) else p.text for p in block.said)],
            )
        )
        for block in view.blocks
        if isinstance(block, Paragraph)
    ]


def test_it_says_where_the_month_stands_and_what_differs_the_most() -> None:
    view = written(letter(), answered())
    title, usual, unfiled = words(view)
    assert view.headline == "Wednesday, December 23"
    assert title == "December has come to $900.00 so far."
    assert usual == (
        "By December 10, a usual month had come to $400.00, so this one is $500.00 over."
        " The largest part is Groceries, $500.00 more than usual."
        " What has no category yet is $80.00 more."
    )
    assert unfiled.startswith("I need you for one thing. $80.00 of December has no category yet.")
    assert isinstance(view.blocks[-1], QueueLink)


def test_what_is_in_pencil_stands_beside_the_total_and_is_in_no_figure() -> None:
    said = " ".join(words(written(letter(), answered())))
    assert "December has come to $900.00" in said and "in pencil for $50.00 of it" in said
    lost = " ".join(words(written(letter(), answered(**{UNFILED: None}))))
    assert "pencil" not in lost and "I can't tell how much of it" in lost
    closer = letter().picked(TOTAL)
    assert closer is not None
    (listing,) = written(closer, answered()).blocks
    assert isinstance(listing, Listing)
    rows = {row.label: row for row in listing.rows}
    assert list(rows) == ["Groceries", "No category yet", "Dining"]  # and none for Income
    dining = rows["Dining"]
    assert (dining.value, dining.high) == ("$20.00", Decimal(65))
    assert dining.details == ["and $45.00 in pencil, not saved yet"]
    assert rows["Groceries"].high is None and not rows["Groceries"].details
    assert sum(row.size for row in listing.rows) == 900
    assert written(closer, answered(**{UNFILED: None})).summary.startswith("I can't tell")


def test_with_nothing_left_to_file_it_asks_for_nothing() -> None:
    filed = {THIS_MONTH: table(("Groceries", "900"))}
    view = written(letter(), answered(**filed))
    assert "I need you" not in " ".join(words(view))
    # The way to the queue stays: an earlier month can wait, and signing is confirmed there.
    assert isinstance(view.blocks[-1], QueueLink)


def test_the_difference_adds_up_and_names_both_directions() -> None:
    closer = letter().picked(OVER)
    assert closer is not None
    view = written(closer, answered())
    assert view.headline == "What makes up the $500.00 over"
    more, less = [block for block in view.blocks if isinstance(block, Listing)]
    assert [(row.label, row.value) for row in more.rows] == [
        ("Groceries", "$500.00 more"),
        ("No category yet", "$80.00 more"),
    ]
    assert [(row.label, row.value) for row in less.rows] == [("Dining", "$80.00 less")]
    assert (more.note, less.note) == ("$580.00 more in all.", "$80.00 less in all.")


def test_too_little_history_is_said_and_nothing_is_compared() -> None:
    short = {BY_MONTH: table(("2026-10", "5"), ("2026-11", "7"), ("2026-12", "900"))}
    _, usual, *_ = words(written(letter(), answered(**short)))
    assert usual == "I can say what is usual once there are 3 full months."


def test_no_data_and_failed_answers_never_read_as_nothing_spent() -> None:
    empty = " ".join(words(written(letter(), answered(**{BY_MONTH: table()}))))
    assert empty.startswith("There is nothing to write about yet.") and "$" not in empty
    failed = " ".join(words(written(letter(), answered(**{BY_MONTH: None}))))
    assert failed == "I can't tell how December is going. The months could not be added up."
    for missing in (BY_NOW, BY_DAY):
        said = words(written(letter(), answered(**{missing: None})))
        assert said[1] == "I can't tell how that compares with a usual month right now."
    said = " ".join(words(written(letter(), answered(**{THIS_MONTH: None, LEFT_OUT: None}))))
    assert "I can't tell what still needs a category in December." in said
    assert "I can't tell which purchases you left out." in said
    flags = {name: None for name in NO_FLAGS}
    said = " ".join(words(written(letter(), answered(**flags))))
    assert "I could not check for odd charges just now." in said


def test_an_odd_charge_can_be_marked_as_expected_from_the_letter() -> None:
    odd = {TWICE: PAIR, MONTHLY: table(), EXPECTED: table()}
    view = written(letter(), answered(**odd))
    (said,) = [b for b in view.blocks if isinstance(b, Paragraph) and b.ways]
    (way,) = said.ways
    assert said.start == "One thing looks odd." and way.label.startswith("Expected: GYM charged")
    flagged = letter().home.flags.block(odd)
    assert isinstance(flagged, Notices)
    assert (way.form, way.values) == (ExpectedForm.name, flagged.items[0].values)


def test_figures_that_disagree_are_not_shown() -> None:
    """An import between two of the questions."""
    later = {BY_NOW: table((None, "81", "0"), ("Dining", "20", "300"), ("Groceries", "800", "900"))}
    assert "$400.00" not in " ".join(words(written(letter(), answered(**later))))
    closer = letter().picked(OVER)
    assert closer is not None
    assert not written(closer, answered(**later)).blocks


def test_only_what_it_offers_can_be_opened() -> None:
    screen = letter()
    assert all(screen.picked(pick) is not None for pick in (TOTAL, OVER, NO_CATEGORY_PICK))
    for pick in ("", "Dining", "category_", "x' OR '1'='1"):
        assert screen.picked(pick) is None
    closer = screen.picked(NO_CATEGORY_PICK)
    assert isinstance(closer, StoresLook) and closer.find("store_nope") is None


# --- against the database ---


@pytest.fixture
def settings(built_settings: DbSettings) -> DbSettings:
    with built_settings.connect(APP_ROLE) as conn:
        load_demo(conn, build_clean(DEFAULT_SEED, TODAY))
        conn.execute(
            "update txn set category_id = null where id in (select id from txn"
            " where category_id is not null order by posted_on desc, dedupe_key limit 15)"
        )
    return built_settings


def letter_of(settings: DbSettings, today: date = TODAY) -> LetterScreen:
    surface = build_pack(settings, today=lambda: today).surface
    assert surface is not None and isinstance(surface.letter, LetterScreen)
    return surface.letter


def shown(screen: Any, root: Path) -> dict[str, Any]:
    found = open_screen(screen, PACK, root, caller=CALLER)
    assert found["error"] is None and [q for q in found["questions"] if q["error"]] == []
    return found["view"]


def amount(text: str) -> Decimal:
    size = Decimal(text.split()[0].replace("$", "").replace(",", ""))
    return -size if text.endswith(("less", "under")) else size


def facts(view: dict[str, Any]) -> list[dict[str, Any]]:
    paragraphs = [b for b in view["blocks"] if b["type"] == "paragraph"]
    return [piece for b in paragraphs for piece in b["said"] if isinstance(piece, dict)]


def test_its_figures_are_the_sum_of_the_rows_behind_them(
    settings: DbSettings, tmp_path: Path
) -> None:
    letter = letter_of(settings)
    view = shown(letter, tmp_path)
    said = facts(view)

    def behind(question: str) -> list[list[Any]]:
        found = open_rows(letter, PACK, question, tmp_path, caller=CALLER)
        assert found is not None and found["error"] is None and not found["truncated"]
        assert found["table"]["columns"][0] == "posted_on"
        return found["table"]["rows"]

    rows = behind(BY_MONTH)
    december = sum(Decimal(row[-1]) for row in rows if row[0].startswith("2026-12"))
    assert next(piece["text"] for piece in said if piece["pick"] == TOTAL) == f"${december:,.2f}"
    # The chart is made of the same rows, so it ends at the same figure.
    (chart,) = [b for b in view["blocks"] if b["type"] == "buildup"]
    assert chart["so_far"][-1]["value"] == f"${december:,.2f}" and len(chart["ends"]) == 2
    limits = " ".join(view["limits"])
    assert "are checked for two things" in limits and "knows nothing of what you plan" in limits


def test_every_level_adds_up_to_the_one_above_and_holds_only_december(
    settings: DbSettings, tmp_path: Path
) -> None:
    letter: Any = letter_of(settings)
    said = facts(shown(letter, tmp_path))
    total = amount(next(piece["text"] for piece in said if piece["pick"] == TOTAL))
    parts, months = shown(letter.picked(TOTAL), tmp_path)["blocks"]
    assert amount(months["lines"][0]["points"][-1]["value"]) == total  # the year ends on it
    assert sum(amount(row["value"]) for row in parts["rows"]) == total
    assert NO_CATEGORY_PICK in [row["pick"] for row in parts["rows"]]
    for part in parts["rows"]:
        closer = letter.picked(part["pick"])
        stores, *months = shown(closer, tmp_path)["blocks"]
        if part["pick"] == NO_CATEGORY_PICK:  # its months can't be asked for
            assert not months
        else:
            assert months[0]["lines"][0]["points"][-1]["value"] == part["value"]
        assert sum(amount(row["value"]) for row in stores["rows"]) == amount(part["value"])
        for store in stores["rows"]:
            found = open_rows(closer, PACK, store["question"], tmp_path, caller=CALLER)
            assert found is not None and found["error"] is None and not found["truncated"]
            assert found["action"] == asdict(LEAVE_OUT) and "id" in found["table"]["columns"]
            purchases = found["table"]["rows"]
            assert sum(Decimal(row[-1]) for row in purchases) == amount(store["value"])
            assert all(row[0].startswith("2026-12") for row in purchases)


@pytest.mark.parametrize("today", [TODAY, date(2026, 11, 30), date(2026, 2, 28)])
def test_the_difference_is_the_sum_of_its_lines(
    built_settings: DbSettings, tmp_path: Path, today: date
) -> None:
    """Also on the last day of a short month, where a longer one had days after it."""
    with built_settings.connect(APP_ROLE) as conn:
        load_demo(conn, build_clean(DEFAULT_SEED, today))
        conn.execute(  # so that the month has something on that day
            "update txn set posted_on = %s where id = (select t.id from txn t join category c"
            " on c.id = t.category_id where c.name = 'Groceries' and t.superseded_by is null"
            " and posted_on between %s and %s order by posted_on desc limit 1)",
            (today, today - timedelta(days=20), today),
        )
    letter: Any = letter_of(built_settings, today)
    over = [piece["text"] for piece in facts(shown(letter, tmp_path)) if piece["pick"] == OVER][1]
    blocks = shown(letter.picked(OVER), tmp_path)["blocks"]
    lines = [amount(row["value"]) for block in blocks for row in block["rows"]]
    assert sum(lines) == amount(over) and len(lines) > 3


def test_no_model_runs_and_each_number_that_opens_has_rows(
    settings: DbSettings, tmp_path: Path
) -> None:
    letter = letter_of(settings)
    view = shown(letter, tmp_path)
    (path,) = tmp_path.glob("*/*.jsonl")
    assert not [event for event in read_trace(path) if isinstance(event, ModelCall)]
    for piece in facts(view):
        if piece["rows"]:
            found = open_rows(letter, PACK, piece["question"], tmp_path, caller=CALLER)
            assert found is not None and found["error"] is None and found["table"]["rows"]


def test_a_purchase_left_out_is_named_and_its_row_opens(
    settings: DbSettings, tmp_path: Path
) -> None:
    with settings.connect(APP_ROLE) as conn:
        conn.execute(
            "update txn set in_totals = false where id = (select t.id from txn t join category c"
            " on c.id = t.category_id where c.name = 'Rent' order by posted_on limit 1)"
        )
    letter = letter_of(settings)
    (left,) = [p for p in facts(shown(letter, tmp_path)) if p["question"] == LEFT_OUT]
    assert left["text"].startswith("1 purchase, $") and left["rows"]
    found = open_rows(letter, PACK, LEFT_OUT, tmp_path, caller=CALLER)
    assert found is not None and found["error"] is None and len(found["table"]["rows"]) == 1
    assert found["action"] == asdict(COUNT_AGAIN)
    sent = found["table"]["rows"][0][found["table"]["columns"].index("id")]
    with settings.connect(APP_ROLE) as conn:
        drafted = PurchaseTotalsForm().draft(conn, {**COUNT_AGAIN.values, "id": sent})
    assert drafted.payload == {"txn": sent, "in_totals": True}


def test_every_row_of_a_purchase_can_be_left_out_and_a_deposit_can_not() -> None:
    top = letter()
    looks = [top, *(top.picked(pick) for pick in (TOTAL, OVER, NO_CATEGORY_PICK))]
    for screen in looks:
        assert screen is not None
        for question in screen.questions():
            if question.rows_sql is None or question.id in (MONEY_IN, EXPECTED):
                assert question.action is None, question.id
            else:
                back = COUNT_AGAIN if question.id == LEFT_OUT else LEAVE_OUT
                assert question.action == back, question.id


# --- the charts ---


def a_year(**categories: list[Any]) -> dict[str, ToolResult | None]:
    """Twelve full months of each category, the oldest first, as the letter's own questions."""
    full = YEAR_MONTHS[1:-1]
    totals = [sum(Decimal(str(v[at])) for v in categories.values()) for at in range(len(full))]
    early = (YEAR_MONTHS[0], "1")  # so that all twelve are full
    found: dict[str, ToolResult | None] = {
        YEAR + BY_MONTH: table(early, *((m, str(v)) for m, v in zip(full, totals, strict=True))),
        YEAR + UNFILED: table(),
    }
    for name, values in categories.items():
        rows = ((m, str(v)) for m, v in zip(full, values, strict=True))
        found[YEAR + category_question(name)] = table(*rows)
    return found


def findings(view: ScreenView) -> list[Line]:
    return [line for block in view.blocks if isinstance(block, Lines) for line in block.lines]


def test_the_month_is_drawn_day_by_day_and_its_finish_is_a_range() -> None:
    (chart,) = [b for b in written(letter(), answered()).blocks if isinstance(b, Buildup)]
    assert chart.so_far[-1].value == "$900.00"
    assert chart.ends == [] and "needs 6 full months" in chart.note  # there are only 3
    months = [f"2026-{n:02}" for n in range(4, 12)]
    days = [
        (f"{month}-{day}", str(spent))
        for n, month in enumerate(months)
        for day, spent in (("05", 200 - n), ("20", 100 + n))
    ]
    more: dict[str, ToolResult | None] = {
        BY_MONTH: table(("2026-03", "1"), *((m, "300") for m in months), ("2026-12", "900")),
        BY_DAY: table(("2026-03-31", "1"), *days, ("2026-12-10", "900")),
        BY_NOW: table((None, "900", str(sum(200 - n for n in range(8))))),
    }
    (chart,) = [b for b in written(letter(), answered(**more)).blocks if isinstance(b, Buildup)]
    assert [end.value for end in chart.ends] == ["$1,000", "$1,007"]
    assert "finishes between $1,000 and $1,007" in chart.note
    assert "came true in" in chart.note


def test_answers_that_do_not_agree_draw_no_chart() -> None:
    view = written(letter(), answered(**{BY_DAY: table(("2026-12-02", "100"))}))
    assert not any(isinstance(block, Buildup) for block in view.blocks)


def test_a_change_over_the_year_is_named_only_when_it_is_real() -> None:
    risen = findings(written(letter(), answered(**a_year(Dining=RISEN, Groceries=FLAT))))[-1]
    assert risen.label == "Dining has changed this year"
    assert risen.note.startswith("Up $200.00 a month: $300.00 on average")
    assert risen.question == YEAR + category_question("Dining")
    flat = findings(written(letter(), answered(**a_year(Dining=FLAT, Groceries=FLAT))))[-1]
    assert flat.label == "No category has clearly changed"
    assert "the last 6 full months with as many before them" in flat.note


def test_too_few_months_say_nothing_about_a_trend() -> None:
    year = a_year(Dining=RISEN, Groceries=FLAT)
    whole = year[YEAR + BY_MONTH]
    assert whole is not None and whole.table is not None
    year[YEAR + BY_MONTH] = table(*whole.table.rows[3:])  # nine full months after the first
    found = findings(written(letter(), answered(**year)))
    assert [line.label for line in found] == ["September 2026 came to the most"]


def test_the_letter_seldom_names_a_change_where_there_is_none() -> None:
    """The bar is `trend.py`'s own, on the same 300 made-up households (ADR 0031)."""
    made_up = households(300)
    names = tuple(sorted({name for house in made_up for name in house} - {"Travel"}))
    asks = LetterScreen(home((*names, "Income", "Travel")), unused)
    unread = {question.id: None for question in asks.questions()}
    alarms = said = 0
    for house in made_up:
        year = a_year(**{name: house[name] for name in names if name in house})
        view = asks.draw({**unread, BY_MONTH: MONTHS, THIS_MONTH: CATEGORIES, **NO_FLAGS, **year})
        labels = [line.label for line in findings(view)]
        alarms += any("has changed" in label for label in labels)
        said += any("changed" in label for label in labels)
    assert said == 300  # each one was looked at
    assert alarms <= 9


@pytest.mark.parametrize(
    ("this", "past", "label", "note"),
    [
        # Three full months together held 9 purchases that came to 90.
        (("6", "60"), ("9", "90"), "more often", "6 purchases by December 10, and usually 3 by"),
        (("3", "90"), ("9", "90"), "for more each time", "$30.00 each on average, and usually $10"),
        (("1", "10"), ("10", "100"), "less often", "1 purchase by December 10, and usually 3.3"),
    ],
)
def test_it_says_whether_there_were_more_purchases_or_dearer_ones(
    this: tuple[str, str], past: tuple[str, str], label: str, note: str
) -> None:
    often = table(("Groceries", *this, *past))
    year = a_year(Dining=FLAT, Groceries=FLAT)
    line = findings(written(letter(), answered(**{**year, HOW_OFTEN: often})))[1]
    assert line.label == f"Groceries: you bought {label}"
    assert note in line.note


def test_the_findings_come_from_the_rows_behind_them(settings: DbSettings, tmp_path: Path) -> None:
    letter = letter_of(settings)
    blocks = shown(letter, tmp_path)["blocks"]
    (chart,) = [b for b in blocks if b["type"] == "buildup"]
    total = next(piece["text"] for piece in facts({"blocks": blocks}) if piece["pick"] == TOTAL)
    assert chart["so_far"][-1]["value"] == total and len(chart["ends"]) == 2
    (stands_out,) = [b for b in blocks if b["type"] == "lines"]
    assert len(stands_out["lines"]) == 3
    for line in stands_out["lines"]:
        found = open_rows(letter, PACK, line["question"], tmp_path, caller=CALLER)
        assert found is not None and found["error"] is None and found["table"]["rows"]
        assert found["action"] == asdict(LEAVE_OUT) and "id" in found["table"]["columns"]
