"""The shapes a pack fills for the page, used by a pack that has nothing to do with money.

If this pack needed anything in the harness that only a finance pack has, that would show here.
"""

import json
from dataclasses import asdict
from decimal import Decimal

import pytest
from garden import ANSWERS, GardenLetter, GardenScreen

from redoubt.surface import (
    Buildup,
    BuildupNames,
    Fact,
    Figure,
    Line,
    Lines,
    Notice,
    Notices,
    PackSurface,
    Paragraph,
    Point,
    Screen,
    ScreenView,
    Span,
    SurfaceError,
    screen_json,
)


def test_a_pack_with_nothing_to_do_with_money_can_offer_a_screen() -> None:
    screen: Screen = GardenScreen()
    assert PackSurface(screens=(screen,)).screens == (screen,)
    shown = json.loads(json.dumps(screen_json(screen.draw(ANSWERS), screen.questions())))
    assert [block["type"] for block in shown["blocks"]] == [
        "figure",
        "series",
        "listing",
        "queue_link",
    ]
    figure, series, listing, _ = shown["blocks"]
    assert (figure["value"], figure["question"]) == ("3.5 L", "water")
    assert series["points"][0] == {
        "label": "Mon",
        "size": 2.5,
        "value": "2.5 L",
        "unfinished": False,
    }
    assert [row["size"] for row in listing["rows"]] == [4.0, 11.0]
    assert shown["limits"] == ["Pots are not counted."]


def test_a_number_with_no_question_behind_it_is_refused() -> None:
    view = ScreenView("h", "s", [Figure("Water", "9 L", "made_up")])
    with pytest.raises(SurfaceError, match="did not ask"):
        screen_json(view, GardenScreen().questions())


def test_a_total_that_grows_reaches_the_page_as_numbers_and_needs_a_question() -> None:
    points = [Point("Mon", Decimal(1), "1 L"), Point("Tue", Decimal(3), "3 L")]

    def growing(question: str) -> Buildup:
        return Buildup(
            "Water",
            so_far=points[:1],
            usual=points,
            spread=[Span(Decimal(0), Decimal(2)), Span(Decimal(1), Decimal(4))],
            ends=[Point("at the least", Decimal(2), "2 L")],
            marks=[Point("5 L", Decimal(5), "5 L")],
            names=BuildupNames("this week", "a usual week", "past weeks", "where it could end"),
            question=question,
        )

    asked = GardenScreen().questions()
    (block,) = screen_json(ScreenView("h", "s", [growing("water")]), asked)["blocks"]
    assert block["type"] == "buildup" and block["spread"][1] == {"low": 1.0, "high": 4.0}
    assert block["names"]["usual"] == "a usual week"
    json.dumps(block)
    with pytest.raises(SurfaceError, match="did not ask"):
        screen_json(ScreenView("h", "s", [growing("made_up")]), asked)


def test_each_small_line_needs_a_question_too() -> None:
    points = [Point("Mon", Decimal(1), "1 L"), Point("Tue", Decimal(2), "2 L", unfinished=True)]
    asked = GardenScreen().questions()
    good = Lines("Beds", [Line("North", points, "water"), Line("South", points, "plants")])
    (block,) = screen_json(ScreenView("h", "s", [good]), asked)["blocks"]
    assert block["type"] == "lines" and block["lines"][1]["points"][0]["size"] == 1.0
    bad = Lines("Beds", [Line("North", points, "water"), Line("South", points, "made_up")])
    with pytest.raises(SurfaceError, match="did not ask"):
        screen_json(ScreenView("h", "s", [bad]), asked)


def test_a_notice_names_its_question_and_the_change_that_settles_it() -> None:
    asked = GardenScreen().questions()

    def noticed(question: str) -> Notices:
        found = Notice("Dry bed", "No water in 3 days", question, "It is fine", "f", {"bed": "N"})
        return Notices("Look at this", [found])

    (block,) = screen_json(ScreenView("h", "s", [noticed("water")]), asked)["blocks"]
    assert block["type"] == "notices" and block["items"][0]["values"] == {"bed": "N"}
    with pytest.raises(SurfaceError, match="did not ask"):
        screen_json(ScreenView("h", "s", [noticed("made_up")]), asked)


def test_a_pack_with_nothing_to_do_with_money_can_write_a_letter() -> None:
    letter = GardenLetter()
    shown = json.loads(json.dumps(screen_json(letter.draw(ANSWERS), letter.questions())))
    (block,) = shown["blocks"]
    assert (block["type"], block["start"], block["title"]) == ("paragraph", "Good morning.", True)
    water, bed = [piece for piece in block["said"] if isinstance(piece, dict)]
    assert water == {"text": "3.5 L", "question": "water", "pick": None, "rows": True}
    assert (bed["pick"], bed["rows"]) == ("north", False)
    assert block["said"][0] == "This week had "


def test_a_number_in_a_sentence_must_name_a_question_that_was_asked() -> None:
    asked = GardenScreen().questions()

    def told(paragraph: Paragraph) -> None:
        screen_json(ScreenView("h", "", [paragraph]), asked)

    told(Paragraph(["It had ", Fact("9 L", "water"), "."], start="Water."))
    with pytest.raises(SurfaceError, match="did not ask"):
        told(Paragraph([Fact("9 L", "made_up")]))
    with pytest.raises(SurfaceError, match="names no question"):
        told(Paragraph(["It had 9 L."]))
    with pytest.raises(SurfaceError, match="names no question"):
        told(Paragraph([Fact("9 L", "water")], start="2 beds are dry."))


def test_a_letter_encloses_only_screens_the_pack_has() -> None:
    letter, garden = GardenLetter(), GardenScreen()
    surface = PackSurface(screens=(garden,), letter=letter, enclosed=("garden",))
    assert surface.every_screen() == (letter, garden)
    assert PackSurface(screens=(garden,)).every_screen() == (garden,)
    with pytest.raises(ValueError, match="doesn't have"):
        PackSurface(screens=(garden,), letter=letter, enclosed=("kitchen",))
    with pytest.raises(ValueError, match="same name"):
        PackSurface(screens=(garden,), letter=garden)


def test_the_harness_has_no_words_of_its_own_for_what_the_data_is() -> None:
    assert set(asdict(PackSurface())["wording"].values()) == {
        "What would you like to know?",
        "item",
        "group",
        "choice or rule",
    }
