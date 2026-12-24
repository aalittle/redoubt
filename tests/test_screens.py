"""Opening a screen: its fixed questions run, are traced, and never turn a failure into a number."""

from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from garden import ANSWERS, BedScreen, GardenScreen, question

from redoubt.ask import Caller
from redoubt.reading import Reading, ReadingUnavailable
from redoubt.screens import open_rows, open_screen
from redoubt.surface import (
    Answers,
    Difference,
    Differences,
    Figure,
    Listing,
    Question,
    Row,
    RowAction,
    ScreenView,
)
from redoubt.tools import Table, ToolResult
from redoubt.trace import (
    ErrorEvent,
    ReadingEvent,
    RunEnd,
    RunStart,
    ToolCallEvent,
    ToolResultEvent,
    TraceEvent,
    read_trace,
)

CALLER = Caller(uuid4(), "owner", "web", uuid4())


def opened(screen: GardenScreen, root: Path) -> tuple[dict[str, Any], list[TraceEvent]]:
    shown = open_screen(screen, "garden_pack", root, caller=CALLER)
    (path,) = root.glob("*/*.jsonl")
    return shown, read_trace(path)


def test_each_question_is_read_run_and_traced_under_its_own_id(tmp_path: Path) -> None:
    screen = GardenScreen()
    shown, events = opened(screen, tmp_path)
    assert shown["error"] is None and shown["view"]["blocks"][0]["value"] == "3.5 L"
    assert screen.ran == [q["sql"] for q in shown["questions"]]
    start, end = events[0], events[-1]
    assert isinstance(start, RunStart) and (start.kind, start.pack) == ("screen", "garden_pack")
    assert isinstance(end, RunEnd) and (end.stop_reason, end.tool_calls) == ("answered", 2)
    for kind in (ReadingEvent, ToolCallEvent, ToolResultEvent):
        assert [e.call_id for e in events if isinstance(e, kind)] == ["water", "plants"]


def test_a_question_that_fails_is_never_a_zero_and_the_others_still_show(tmp_path: Path) -> None:
    shown, events = opened(GardenScreen({"plants": ANSWERS["plants"]}), tmp_path)
    figure, _, listing, _ = shown["view"]["blocks"]
    assert figure["value"] == "can't tell"
    assert len(listing["rows"]) == 2
    assert [q["error"] for q in shown["questions"]] == ["the query took too long", None]
    assert [e.ok for e in events if isinstance(e, ToolResultEvent)] == [False, True]


def test_an_answer_that_was_cut_short_is_no_answer(tmp_path: Path) -> None:
    cut = ToolResult(data={}, truncated=True, table=Table(("c",), (("3.5",),)))
    shown, _ = opened(GardenScreen({**ANSWERS, "water": cut}), tmp_path)
    assert shown["view"]["blocks"][0]["value"] == "can't tell"
    assert "too many rows" in shown["questions"][0]["error"]


def test_a_question_with_no_sql_is_not_run(tmp_path: Path) -> None:
    class Unsure(GardenScreen):
        def questions(self) -> Sequence[Question]:
            unread = Question("water", "Water", Reading((), None, ("which bed?",)))
            return [unread, question("plants", "Plants")]

    screen = Unsure()
    shown, events = opened(screen, tmp_path)
    assert screen.ran == ["SELECT plants FROM beds"]
    assert shown["questions"][0]["error"] == "which bed?"
    end = events[-1]
    assert isinstance(end, RunEnd) and end.tool_calls == 1


class Unreadable(GardenScreen):
    def questions(self) -> Sequence[Question]:
        raise ReadingUnavailable("the database is down")


class Twice(GardenScreen):
    def questions(self) -> Sequence[Question]:
        return [question("water", "Water"), question("water", "Water again")]


class Unasked(GardenScreen):
    def draw(self, answers: Answers) -> ScreenView:
        return ScreenView("h", "s", [Figure("Water", "9 L", "rain")])


@pytest.mark.parametrize(
    ("screen", "error"),
    [
        (Unreadable(), "the database is down"),
        (Twice(), "internal error: ValueError"),
        (Unasked(), "internal error: SurfaceError"),
    ],
)
def test_a_screen_that_cannot_be_drawn_shows_no_figures(
    screen: GardenScreen, error: str, tmp_path: Path
) -> None:
    shown, events = opened(screen, tmp_path)
    assert (shown["view"], shown["error"]) == (None, error)
    assert any(isinstance(e, ErrorEvent) for e in events)
    end = events[-1]
    assert isinstance(end, RunEnd) and (end.stop_reason, end.error) == ("error", error)


def test_the_rows_behind_a_number_are_found_and_traced(tmp_path: Path) -> None:
    screen = GardenScreen()
    found = open_rows(screen, "garden_pack", "plants", tmp_path, caller=CALLER)
    assert found is not None and found["table"]["rows"] == [["North", "bean"], ["South", "leek"]]
    assert screen.ran == ["SELECT bed, plants FROM beds"]
    (path,) = tmp_path.glob("*/*.jsonl")
    end = read_trace(path)[-1]
    assert isinstance(end, RunEnd) and (end.stop_reason, end.tool_calls) == ("answered", 1)
    assert found["action"] is None
    assert open_rows(screen, "garden_pack", "rain", tmp_path, caller=CALLER) is None


def test_a_row_can_offer_the_one_change_its_question_names(tmp_path: Path) -> None:
    class Weeding(GardenScreen):
        def questions(self) -> list[Question]:
            action = RowAction("Pull it up", "weed", "bed", {"now": "yes"})
            return [replace(question, action=action) for question in super().questions()]

    found = open_rows(Weeding(), "garden_pack", "plants", tmp_path, caller=CALLER)
    assert found is not None and found["action"] == {
        "label": "Pull it up",
        "form": "weed",
        "column": "bed",
        "values": {"now": "yes"},
    }


# --- a closer look ---


def test_a_question_behind_the_view_is_listed_and_run_only_for_its_rows(tmp_path: Path) -> None:
    screen = BedScreen("North", [])
    shown, events = opened(screen, tmp_path)
    assert shown["error"] is None and [q["id"] for q in shown["questions"]] == ["plants", "bean"]
    assert screen.ran == ["SELECT plants FROM beds"]
    assert [e.call_id for e in events if isinstance(e, ReadingEvent)] == ["plants"]
    found = open_rows(screen, "garden_pack", "bean", tmp_path, caller=CALLER)
    assert found is not None and found["error"] is None
    assert screen.ran[1:] == ["SELECT bed, bean FROM beds"]
    assert open_rows(screen, "garden_pack", "rain", tmp_path, caller=CALLER) is None


ONE = Decimal(1)


@pytest.mark.parametrize(
    "block",
    [
        Differences("More", [], ONE, "rain"),
        Differences("More", [Difference("Beans", ONE, "1", "rain")], ONE, "water"),
        Listing("Beds", [Row("North", ONE, "1", question="rain")], "water"),
    ],
)
def test_a_part_whose_question_was_not_asked_stops_the_screen(
    block: Differences | Listing, tmp_path: Path
) -> None:
    class Unasked(GardenScreen):
        def draw(self, answers: Answers) -> ScreenView:
            return ScreenView("h", "s", [block])

    shown, _ = opened(Unasked(), tmp_path)
    assert (shown["view"], shown["error"]) == (None, "internal error: SurfaceError")


def test_a_question_behind_the_view_cannot_take_the_id_of_an_asked_one(tmp_path: Path) -> None:
    class Same(GardenScreen):
        def draw(self, answers: Answers) -> ScreenView:
            return ScreenView("h", "s", [], behind=[question("water", "Other water")])

    shown, _ = opened(Same(), tmp_path)
    assert (shown["view"], shown["error"]) == (None, "internal error: ValueError")
