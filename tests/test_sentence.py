"""Asking by changing words: every sentence states a whole reading, and a typed question fills one
in or is declined for a stated reason. Nothing here may run a model."""

from dataclasses import asdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from household_finance.demo import load_demo
from household_finance.generator.household import DEFAULT_SEED, build_clean
from household_finance.left_out import LEAVE_OUT
from household_finance.letter import OVER, TOTAL
from household_finance.sentence import CAME_IN, WHAT, Asked
from household_finance.spend import build_pack
from household_finance.typed import NO_ADVICE, AskingScreen

from redoubt.ask import Caller
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.screens import hear, open_rows, open_screen
from redoubt.surface import Option, Sentence, Word
from redoubt.trace import ModelCall, ReadingEvent, RunEnd, read_trace

TODAY = date(2026, 12, 23)
CALLER = Caller(uuid4(), "owner", "web", uuid4())
PACK = "household_finance"


@pytest.fixture
def sheet(built_settings: DbSettings) -> AskingScreen:
    with built_settings.connect(APP_ROLE) as conn:
        load_demo(conn, build_clean(DEFAULT_SEED, TODAY))
    return asking(built_settings)


def asking(settings: DbSettings, today: date = TODAY) -> AskingScreen:
    surface = build_pack(settings, today=lambda: today).surface
    assert surface is not None and isinstance(surface.asking, AskingScreen)
    return surface.asking


def answer(sheet: AskingScreen, pick: str, root: Path) -> dict[str, Any]:
    screen = sheet.picked(pick)
    assert screen is not None, pick
    found = open_screen(screen, PACK, root, caller=CALLER)
    assert found["error"] is None and [q for q in found["questions"] if q["error"]] == []
    return found["view"]


def figures(view: dict[str, Any]) -> list[Decimal]:
    return [cash(b["value"]) for b in view["blocks"] if b["type"] == "figure"]


def cash(text: str) -> Decimal:
    return Decimal(text.replace("$", "").replace(",", ""))


def typed(sheet: AskingScreen, text: str) -> tuple[str | None, str, bool]:
    heard = sheet.hear(text)
    return (heard.said or None), heard.note, heard.declined


# --- the audit's 14 questions ---

SO_FAR = "December 2026 so far"
AUDIT = {
    "How much did I spend this month?": (
        f"How much did we spend on everything but Travel in {SO_FAR}?"
    ),
    "What are my subscriptions?": "What do we pay every month?",
    "Show my biggest purchases in November": (
        "What cost us the most out of everything in November 2026?"
    ),
    "Which stores did I spend the most at this year?": (
        "Which stores took the most of everything in 2026 so far?"
    ),
    "Why was December higher?": (
        f"How much did we spend on everything but Travel in {SO_FAR}, next to a usual month?"
    ),
    "Groceries last month vs the month before": (
        "How much did we spend on Groceries in November 2026, next to the month before?"
    ),
    "How much did I spend on groceries in November?": (
        "How much did we spend on Groceries in November 2026?"
    ),
    "How much did I spend at Warehouse of Wonders in October?": (
        "How much did we spend at WAREHOUSE OF WONDERS in October 2026?"
    ),
    "What were my top 5 stores this year?": (
        "Which stores took the most of everything in 2026 so far?"
    ),
    "How much did I spend on dining by month?": (
        "How much did we spend on Dining in the last 12 full months?"
    ),
    "What was my income in November?": "How much income came in in November 2026?",
}


@pytest.mark.parametrize("question", AUDIT)
def test_the_audits_questions_fill_in_a_sentence_and_are_answered(
    sheet: AskingScreen, tmp_path: Path, question: str
) -> None:
    heard = sheet.hear(question)
    assert heard.said == AUDIT[question] and not heard.declined
    assert heard.pick is not None
    assert answer(sheet, heard.pick, tmp_path)["headline"]


def test_the_audits_other_three_are_declined_for_a_reason(sheet: AskingScreen) -> None:
    said, note, declined = typed(sheet, "Am I spending too much on eating out?")
    assert declined and NO_ADVICE in note
    assert said == f"How much did we spend on Dining in {SO_FAR}, next to a usual month?"
    said, note, declined = typed(sheet, "Can I afford a trip in March?")
    assert declined and NO_ADVICE in note
    assert said == "How much did we spend on Travel in 2026 so far?"
    said, note, declined = typed(sheet, "How much on coffee last month?")
    assert declined and said is None and "'coffee'" in note


# --- never something else ---


@pytest.mark.parametrize(
    ("question", "why"),
    [
        ("How much did I spend on groceries over $100?", "over or under an amount"),
        ("How much on groceries more than $100 in November?", "over or under an amount"),
        ("How much did my wife spend on groceries?", "who paid"),
        ("Groceries and rent in November", "one at a time"),
        ("How many times did I buy groceries?", "count"),
        ("What is my average purchase?", "count"),
        ("How much was refunded in November?", "refunds"),
        ("Everything except rent last month", "leave that out"),
        ("All but rent last month", "leave that out"),
        ("How much did I not spend?", "'not'"),
        ("How much did I spend last week?", "some days"),
        ("How much did I spend in 2019?", "none of them"),
        ("November vs August", "only compare one month"),
        ("Groceries vs dining last month", "only compare one month"),
        ("Will I have enough next month?", "don't give advice"),
        ("How much will I spend next month?", "what comes next"),
        ("What share of my spending is groceries?", "a percentage"),
        ("My last 5 purchases", "'last 5'"),
        ("How much did I earn on groceries?", "no place"),
        ("Income by store", "count"),
        ("What was paid in November?", "money in or money out"),
        ("What's the weather?", "'weather'"),
        ("What do I pay every month in November?", "not for a time you name"),
    ],
)
def test_what_the_sentence_cant_say_is_declined(
    sheet: AskingScreen, question: str, why: str
) -> None:
    said, note, declined = typed(sheet, question)
    assert (said, declined) == (None, True) and why in note


@pytest.mark.parametrize(
    "question",
    [
        "What was my income in November?",
        "How much did I earn in November?",
        "How much did I get paid in November?",
        "How much came in in November?",
        "How much did I make in November?",
        "How much was I paid in November?",
        "What was my pay in November?",
        "Why was my income lower in November?",
        "November income vs a usual month",
    ],
)
def test_income_is_never_answered_with_spending(
    sheet: AskingScreen, tmp_path: Path, question: str
) -> None:
    heard = sheet.hear(question)
    assert heard.pick is not None and heard.pick.startswith(f"{CAME_IN}.")
    screen = sheet.picked(heard.pick)
    assert screen is not None
    first, each, _ = screen.questions()
    for asked in (first, each):
        assert "category = 'Income'" in (asked.reading.sql or "")
    found = open_rows(screen, PACK, first.id, tmp_path, caller=CALLER)
    assert found is not None and found["table"] is not None
    assert found["action"] is None  # there is no leaving pay out of what was spent
    paid = sum(Decimal(row[-1]) for row in found["table"]["rows"])
    assert paid > 0 and figures(answer(sheet, heard.pick, tmp_path))[0] == paid


def test_the_sentence_can_be_typed_as_it_is_written(sheet: AskingScreen) -> None:
    for what in WHAT:
        for when in sheet.whens(what)[-3:] or [sheet.now]:
            for beside in sheet.besides(what, when) or ["nothing"]:
                asked = sheet.fit(Asked(what, sheet.first.about, when, beside))
                assert sheet.hear(sheet.said(asked)).pick == asked.pick, sheet.said(asked)


def test_what_was_assumed_is_said(sheet: AskingScreen) -> None:
    assert SO_FAR in typed(sheet, "How much did I spend on gas?")[1]
    assert "not why" in typed(sheet, "Why was November higher?")[1]


# --- the figures ---


def test_the_first_sentence_is_the_letters_own_figure(
    built_settings: DbSettings, sheet: AskingScreen, tmp_path: Path
) -> None:
    surface = build_pack(built_settings, today=lambda: TODAY).surface
    assert surface is not None and surface.letter is not None
    letter = open_screen(surface.letter, PACK, tmp_path, caller=CALLER)["view"]
    facts = [
        piece
        for block in letter["blocks"]
        if block["type"] == "paragraph"
        for piece in block["said"]
        if isinstance(piece, dict)
    ]
    total = next(cash(fact["text"]) for fact in facts if fact["pick"] == TOTAL)
    usual, over = [fact["text"] for fact in facts if fact["pick"] == OVER]
    view = answer(sheet, sheet.first.pick, tmp_path)
    assert figures(view) == [total, cash(usual)]
    assert over.split()[0] in view["summary"]


def test_every_kind_of_question_is_answered_for_every_time(
    sheet: AskingScreen, tmp_path: Path
) -> None:
    for what in WHAT:
        for when in sheet.whens(what) or [sheet.now]:
            asked = sheet.fit(Asked(what, sheet.first.about, when, "usual"))
            view = answer(sheet, asked.pick, tmp_path)
            (sentence,) = [b for b in view["blocks"] if b["type"] == "sentence"]
            assert ".".join(word["chosen"] for word in sentence["words"]) == asked.pick


def test_a_months_figure_its_rows_and_its_bar_agree(sheet: AskingScreen, tmp_path: Path) -> None:
    pick = sheet.hear("Groceries last month vs the month before").pick
    assert pick is not None
    view = answer(sheet, pick, tmp_path)
    november, october = figures(view)
    (chart,) = [b for b in view["blocks"] if b["type"] == "series"]
    bars = {point["label"]: cash(point["value"]) for point in chart["points"]}
    assert (bars["November 2026"], bars["October 2026"]) == (november, october)
    assert f"${abs(november - october):,.2f}" in view["summary"]
    screen = sheet.picked(pick)
    assert screen is not None
    rows = open_rows(screen, PACK, "asked", tmp_path, caller=CALLER)
    assert rows is not None and rows["table"] is not None
    assert sum(Decimal(row[-1]) for row in rows["table"]["rows"]) == november
    assert rows["action"] == asdict(LEAVE_OUT) and "id" in rows["table"]["columns"]


def test_each_line_of_a_ranking_opens_rows_that_add_up_to_it(
    sheet: AskingScreen, tmp_path: Path
) -> None:
    for question in (
        "Which stores did I spend the most at in November?",
        "What did I spend most on",
    ):
        pick = sheet.hear(question).pick
        assert pick is not None
        (listing,) = [b for b in answer(sheet, pick, tmp_path)["blocks"] if b["type"] == "listing"]
        assert listing["rows"]
        for row in (r for r in listing["rows"] if r["label"] != "No category yet"):
            screen = sheet.picked(pick)
            assert screen is not None and row["question"] is not None
            found = open_rows(screen, PACK, row["question"], tmp_path, caller=CALLER)
            assert found is not None and found["table"] is not None
            assert sum(Decimal(r[-1]) for r in found["table"]["rows"]) == cash(row["value"])


def test_a_time_before_the_records_start_is_said(sheet: AskingScreen, tmp_path: Path) -> None:
    for question in ("How much did I spend last year?", "Which stores took the most last year?"):
        pick = sheet.hear(question).pick
        assert pick is not None
        assert "Your records start in" in answer(sheet, pick, tmp_path)["summary"]


# --- what comes from the browser, and the record ---


@pytest.mark.parametrize(
    "pick",
    [
        "",
        "spent.all.2026-11",
        "spent.all.2026-11.usual.x",
        "spent.all.' OR 1=1.usual",
        "spent.category_0.2026-11.usual",
        "nope.all.2026-11.usual",
        "spent.all.2019-01.usual",
    ],
)
def test_words_that_are_not_in_the_lists_are_refused(sheet: AskingScreen, pick: str) -> None:
    assert sheet.picked(pick) is None


def test_a_word_with_no_place_any_more_goes_back_to_one_that_has(sheet: AskingScreen) -> None:
    store = next(key for key, about in sheet.about.items() if about.stores)
    fitted = sheet.fit(Asked("stores", store, "last_3", "before"))
    assert fitted == Asked("stores", next(iter(sheet.about)), "last_3", "nothing")


def test_typing_and_answering_are_recorded_and_run_no_model(
    sheet: AskingScreen, tmp_path: Path
) -> None:
    heard = hear(sheet, PACK, "What was my income in November?", tmp_path, caller=CALLER)
    answer(sheet, heard["pick"], tmp_path)
    declined = hear(sheet, PACK, "How much on coffee?", tmp_path, caller=CALLER)
    events = {p.stem: list(read_trace(p)) for p in tmp_path.glob("*/*.jsonl")}
    assert len(events) == 3
    assert not [e for run in events.values() for e in run if isinstance(e, ModelCall)]
    first = events[heard["run_id"]]
    (reading,) = [e for e in first if isinstance(e, ReadingEvent)]
    assert reading.fields == {"sentence": "How much income came in in November 2026?"}
    last = events[declined["run_id"]]
    (reading,) = [e for e in last if isinstance(e, ReadingEvent)]
    assert "'coffee'" in reading.missing[0]
    assert [e.stop_reason for e in last if isinstance(e, RunEnd)] == ["declined"]


def test_a_sentence_must_be_able_to_send_back_what_it_shows() -> None:
    with pytest.raises(ValueError, match="full stop"):
        Sentence([Word("a", "", [Option("x.y", "X")], "x.y")])
    with pytest.raises(ValueError, match="not in its list"):
        Sentence([Word("a", "", [Option("x", "X")], "y")])
