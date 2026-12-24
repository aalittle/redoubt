"""The shapes a pack fills for the page, used by a pack that has nothing to do with money.

If this pack needed anything in the harness that only a finance pack has, that would show here.
"""

import json
from collections.abc import Sequence
from dataclasses import asdict
from decimal import Decimal

import pytest

from redoubt.reading import Reading, ReadingField
from redoubt.surface import (
    Answers,
    Figure,
    Listing,
    PackSurface,
    Point,
    Question,
    QueueLink,
    Row,
    Screen,
    ScreenView,
    Series,
    SurfaceError,
    screen_json,
)
from redoubt.tools import Table, ToolResult


def question(name: str, label: str) -> Question:
    fields = (ReadingField("measure", name, "default"),)
    return Question(name, label, Reading(fields, f"SELECT {name} FROM beds"))


class GardenScreen:
    """How the garden is doing. Its questions have fixed readings, like any screen's."""

    name = "garden"
    title = "The garden"

    def questions(self) -> Sequence[Question]:
        return [question("water", "Water this week"), question("plants", "Plants in each bed")]

    def draw(self, answers: Answers) -> ScreenView:
        water, plants = answers["water"], answers["plants"]
        litres = None if water is None or water.table is None else water.table.rows[0][0]
        beds = () if plants is None or plants.table is None else plants.table.rows
        return ScreenView(
            headline="Two beds are dry",
            summary="The rain on Tuesday reached the others.",
            blocks=[
                Figure("Water", "can't tell" if litres is None else f"{litres} L", "water"),
                Series(
                    "By day",
                    [
                        Point("Mon", Decimal("2.5"), "2.5 L"),
                        Point("Tue", Decimal(1), "1 L", unfinished=True),
                    ],
                    "water",
                ),
                Listing(
                    "Beds",
                    [Row(str(bed), Decimal(str(n)), f"{n} plants") for bed, n in beds],
                    "plants",
                ),
                QueueLink("Name 3 seedlings"),
            ],
            limits=["Pots are not counted."],
        )


def result(*rows: tuple[str, ...]) -> ToolResult:
    columns = tuple(f"c{n}" for n in range(len(rows[0])))
    return ToolResult(data={}, summary="", row_count=len(rows), table=Table(columns, rows))


ANSWERS = {"water": result(("3.5",)), "plants": result(("North", "4"), ("South", "11"))}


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


def test_the_harness_has_no_words_of_its_own_for_what_the_data_is() -> None:
    assert set(asdict(PackSurface())["wording"].values()) == {
        "What would you like to know?",
        "item",
        "group",
        "choice or rule",
    }
