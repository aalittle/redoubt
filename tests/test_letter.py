"""The letter: its figures are Home's, and each level that opens adds up to the one above."""

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from household_finance.demo import load_demo
from household_finance.generator.household import DEFAULT_SEED, build_clean
from household_finance.home import BY_DAY, BY_MONTH, THIS_MONTH, UNFILED
from household_finance.left_out import LEFT_OUT
from household_finance.letter import BY_NOW, NO_CATEGORY_PICK, OVER, TOTAL, LetterScreen, StoresLook
from household_finance.spend import build_pack
from test_home import NO_FLAGS, home
from test_year import table, unused

from redoubt.ask import Caller
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.screens import open_rows, open_screen
from redoubt.surface import Listing, Paragraph, QueueLink, Screen, ScreenView, screen_json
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
    return {**answers, **changed}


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
    assert not any(isinstance(block, QueueLink) for block in view.blocks)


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


def screens(settings: DbSettings, today: date = TODAY) -> tuple[Screen, Screen]:
    surface = build_pack(settings, today=lambda: today).surface
    assert surface is not None and surface.letter is not None
    return surface.letter, surface.screens[0]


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


def test_the_figures_are_homes_to_the_cent(settings: DbSettings, tmp_path: Path) -> None:
    letter, home = screens(settings)
    said, tiles = facts(shown(letter, tmp_path)), shown(home, tmp_path)
    total = next(piece["text"] for piece in said if piece["pick"] == TOTAL)
    figures = {b["label"]: b["value"] for b in tiles["blocks"] if b["type"] == "figure"}
    assert total == figures["December so far"]
    usual, over = [piece["text"] for piece in said if piece["pick"] == OVER]
    assert f"had come to {usual}" in tiles["summary"] and over in tiles["summary"]
    (parts,) = [b for b in tiles["blocks"] if b["type"] == "listing"]
    (unfiled,) = [row["value"] for row in parts["rows"] if row["label"] == "No category yet"]
    assert unfiled in [piece["text"] for piece in said if piece["question"] == THIS_MONTH]


def test_every_level_adds_up_to_the_one_above_and_holds_only_december(
    settings: DbSettings, tmp_path: Path
) -> None:
    letter: Any = screens(settings)[0]
    said = facts(shown(letter, tmp_path))
    total = amount(next(piece["text"] for piece in said if piece["pick"] == TOTAL))
    (parts,) = shown(letter.picked(TOTAL), tmp_path)["blocks"]
    assert sum(amount(row["value"]) for row in parts["rows"]) == total
    assert NO_CATEGORY_PICK in [row["pick"] for row in parts["rows"]]
    for part in parts["rows"]:
        closer = letter.picked(part["pick"])
        (stores,) = shown(closer, tmp_path)["blocks"]
        assert sum(amount(row["value"]) for row in stores["rows"]) == amount(part["value"])
        for store in stores["rows"]:
            found = open_rows(closer, PACK, store["question"], tmp_path, caller=CALLER)
            assert found is not None and found["error"] is None and not found["truncated"]
            assert found["action"] is None and "id" not in found["table"]["columns"]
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
    letter: Any = screens(built_settings, today)[0]
    over = [piece["text"] for piece in facts(shown(letter, tmp_path)) if piece["pick"] == OVER][1]
    blocks = shown(letter.picked(OVER), tmp_path)["blocks"]
    lines = [amount(row["value"]) for block in blocks for row in block["rows"]]
    assert sum(lines) == amount(over) and len(lines) > 3


def test_no_model_runs_and_each_number_that_opens_has_rows(
    settings: DbSettings, tmp_path: Path
) -> None:
    letter = screens(settings)[0]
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
    letter = screens(settings)[0]
    (left,) = [p for p in facts(shown(letter, tmp_path)) if p["question"] == LEFT_OUT]
    assert left["text"].startswith("1 purchase, $") and left["rows"]
    found = open_rows(letter, PACK, LEFT_OUT, tmp_path, caller=CALLER)
    assert found is not None and found["error"] is None and len(found["table"]["rows"]) == 1
