"""Pay and card payments are asked about, and no total counts them before that (ADR 0049)."""

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from functools import cached_property
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from household_finance.categorize import propose
from household_finance.generator.household import DEFAULT_SEED
from household_finance.generator.writer import build_files
from household_finance.kinds import KINDS
from household_finance.letter import LetterScreen
from household_finance.money_in import MoneyRow, to_ask
from household_finance.screens import MoneyInForm
from household_finance.spend import build_pack
from psycopg.rows import TupleRow
from test_categorize import World
from test_import import _import  # pyright: ignore[reportPrivateUsage]

from redoubt.approvals import approve
from redoubt.ask import Caller
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.screens import open_rows, open_screen
from redoubt.surface import SurfaceError

TODAY = date(2026, 12, 23)
KEY = b"k" * 32
CALLER = Caller(uuid4(), "owner", "web", uuid4())
PACK = "household_finance"
PROFILE = "card_debit_credit"  # date, description, money out, money in, card number


# --- what is asked about: no database ---


def money(name: str, day: int, cents: int, kind: str = "checking", **more: Any) -> MoneyRow:
    day_of = date(2026, 1 + day // 28, 1 + day % 28)
    return MoneyRow(str(uuid4()), name.lower(), name, kind, day_of, cents, **more)


def asked(*rows: MoneyRow) -> set[str]:
    found = to_ask(rows)
    return {f"{row.description} {found[row.id][0]}" for row in rows if row.id in found}


def test_a_deposit_that_repeats_may_be_pay_and_one_that_does_not_is_left_alone() -> None:
    assert asked(money("ACME", 1, 90000), money("ACME", 15, 90000)) == {"ACME pay"}
    assert asked(money("ACME", 1, 90000)) == set()
    assert asked(money("ACME PAYROLL", 1, 90000)) == {"ACME PAYROLL pay"}  # it says so itself
    assert asked(money("ACME", 1, 90000), money("ACME", 2, 90000)) == set()  # one event, twice
    assert asked(money("INTEREST", 1, 120), money("INTEREST", 29, 130)) == set()


def test_money_back_from_a_store_is_not_asked_about() -> None:
    bought = [money("SHOP", day, -20000) for day in (1, 9)]
    back = [money("SHOP", day, 15000) for day in (3, 30)]
    assert asked(*bought, *back) == set()
    on_card = [money("SHOP", 1, -20000, "credit"), money("SHOP", 3, 15000, "credit")]
    assert asked(*on_card) == set()


def test_money_into_a_card_that_no_store_explains_is_asked_about() -> None:
    assert asked(money("PAYMENT THANK YOU", 1, 5000, "credit")) == {
        "PAYMENT THANK YOU card_payment"
    }
    assert asked(money("MERCI", 1, 5000, "credit")) == {"MERCI card_payment"}
    assert asked(money("PAYMENT THANK YOU", 1, 5000, "savings")) == set()  # counts nowhere


@pytest.mark.parametrize(
    ("earlier", "answer"),
    [
        ({"asked": "pay", "answer": "refund"}, "refund"),
        ({"asked": "pay", "answer": "unsure"}, "unsure"),
        ({"asked": "pay", "answer": None}, None),
        ({"category": "Income", "out_of_spending": True}, "yes"),
        ({"category": "Gifts"}, "refund"),
    ],
)
def test_a_name_that_was_answered_before_keeps_its_answer(
    earlier: Mapping[str, Any], answer: str | None
) -> None:
    old, new = money("ACME PAYROLL", 1, 90000, **earlier), money("ACME PAYROLL", 15, 90000)
    assert to_ask([old, new]) == {
        new.id: ("pay", answer),
        **({} if "asked" in earlier or "category" in earlier else {old.id: ("pay", answer)}),
    }


# --- against Postgres ---


def screens(settings: DbSettings) -> Sequence[Any]:
    surface = build_pack(settings, today=lambda: TODAY).surface
    assert surface is not None
    assert isinstance(surface.letter, LetterScreen)
    return [surface.letter.home, *surface.screens]


def opened(screen: Any, root: Path) -> dict[str, Any]:
    found = open_screen(screen, PACK, root, caller=CALLER)
    assert found["error"] is None and not [q for q in found["questions"] if q["error"]]
    return found["view"]


def home(settings: DbSettings, root: Path) -> dict[str, Any]:
    return opened(screens(settings)[0], root)


def asking(view: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [block for block in view["blocks"] if block["type"] == "asking"]


def total(view: Mapping[str, Any]) -> str | None:
    found = [b for b in view["blocks"] if b.get("label") == "December so far"]
    return found[0]["value"] if found else None


class Household:
    """An empty household's files, and an owner who answers."""

    def __init__(self, settings: DbSettings, conn: psycopg.Connection[TupleRow], root: Path):
        self.settings, self.conn, self.root = settings, conn, root

    def card(self, *lines: tuple[str, str, str, str]) -> int:
        text = "\n".join("\t".join((*line, "4500")) for line in lines)
        return _import(self.settings, text.encode(), PROFILE, "Visa").to_ask

    @cached_property
    def world(self) -> World:  # it needs the owner that the first import makes
        return World(self.conn, self.root)

    def home(self) -> dict[str, Any]:
        return home(self.settings, self.root)

    def press(self, block: Mapping[str, Any], at: int) -> str:
        """As the page does: the form drafts, and the owner approves."""
        draft = MoneyInForm().draft(self.conn, block["answers"][at]["values"])
        return self.world.apply(draft.kind, dict(draft.payload), draft.affected_rows)

    def value(self, query: str) -> Any:
        row = self.conn.execute(query.encode()).fetchone()
        return None if row is None else row[0]


@pytest.fixture
def household(built_settings: DbSettings, tmp_path: Path) -> Any:
    with built_settings.connect(APP_ROLE, autocommit=True) as conn:
        yield Household(built_settings, conn, tmp_path / "traces")


CARD = (
    ("2026-12-01", "CORNER BAKERY", "40.00", ""),
    ("2026-12-03", "PAYMENT THANK YOU", "", "500.00"),
    ("2026-12-05", "BOOKSHOP", "60.00", ""),
    ("2026-12-06", "BOOKSHOP", "", "10.00"),
)
YES, REFUND, UNSURE = 0, 1, 2


def test_the_sample_household_with_nothing_filed_shows_no_negative_spending(
    built_settings: DbSettings, household: Household, tmp_path: Path
) -> None:
    files = build_files(DEFAULT_SEED, TODAY, KEY)
    for name, kind in (("chequing", "checking"), ("savings", "savings"), ("visa", "credit")):
        _import(built_settings, files[f"clean/{name}.csv"], f"synthetic_{name}", name, kind, KEY)
    assert household.value("select count(*) from txn where category_id is not null") == 0
    view = household.home()
    (first,) = asking(view)
    assert first["label"] == "Is this your pay?" and "PAYROLL" in first["detail"][0]
    assert total(view) is None and len(view["blocks"]) == 1  # in place of the total

    # Year has no question on it, and counts none of that money.
    year = opened(screens(built_settings)[1], tmp_path)
    (months,) = [b for b in year["blocks"] if b.get("label") == "Each month"]
    assert len(months["points"]) > 10 and min(point["size"] for point in months["points"]) > 0

    while total(view) is None:
        (block,) = asking(view)
        assert household.press(block, YES) == "applied"
        view = household.home()
    figures = [b["value"] for b in view["blocks"] if b["type"] == "figure"]
    assert figures and not [value for value in figures if value.startswith("-")]
    assert asking(view) == []


def test_with_only_a_card_its_payments_are_asked_about_and_leave_the_total(
    household: Household,
) -> None:
    assert household.card(*CARD) == 1
    view = household.home()
    (block,) = asking(view)
    assert block["label"] == "Is this a payment to your card?"
    assert block["detail"] == ["PAYMENT THANK YOU: 1 deposit, $500.00 in all, on 2026-12-03."]
    screen = screens(household.settings)[0]
    rows = open_rows(screen, PACK, block["question"], household.root, caller=CALLER)
    assert rows is not None and rows["table"]["rows"] == [
        ["2026-12-03", "PAYMENT THANK YOU", "Visa", "500.00"]
    ]
    assert household.press(block, YES) == "applied"
    view = household.home()
    assert (total(view), asking(view)) == ("$90.00", [])  # 40 + 60 - 10 back from the bookshop
    made = household.value("select in_totals::text from category where name = 'Card payments'")
    assert made == "false"


def test_a_no_counts_it_as_money_back(household: Household) -> None:
    household.card(*CARD)
    (block,) = asking(household.home())
    assert household.press(block, REFUND) == "applied"
    view = household.home()
    assert (total(view), asking(view)) == ("-$410.00", [])  # the person said so


def test_not_sure_stays_open_out_of_the_total_and_is_asked_again(household: Household) -> None:
    household.card(*CARD)
    (block,) = asking(household.home())
    assert household.press(block, UNSURE) == "applied"
    view = household.home()
    assert total(view) == "$90.00"
    (note,) = [b["note"] for b in view["blocks"] if b.get("label") == "December so far"]
    assert "1 deposit you haven't named yet, $500.00 in all" in note
    (again,) = asking(view)
    assert [one["label"] for one in again["answers"]] == [
        "Yes, a payment to my card",
        "No, money back from a store",
    ]
    assert household.press(again, YES) == "applied"
    assert asking(household.home()) == []


@pytest.mark.parametrize("answer", [YES, REFUND, UNSURE])
def test_a_later_import_asks_only_about_something_new(household: Household, answer: int) -> None:
    household.card(*CARD)
    (block,) = asking(household.home())
    household.press(block, answer)
    same = ("2026-12-10", "PAYMENT THANK YOU", "", "70.00")
    assert household.card(*CARD, same) == 0
    assert total(household.home()) == {YES: "$90.00", REFUND: "-$480.00", UNSURE: "$90.00"}[answer]
    assert household.card(*CARD, same, ("2026-12-11", "MERCI BEAUCOUP", "", "30.00")) == 1
    (block,) = asking(household.home())
    assert block["detail"][0].startswith("MERCI BEAUCOUP: 1 deposit")


def test_an_answer_covers_exactly_what_the_question_showed(household: Household) -> None:
    household.card(*CARD)
    (block,) = asking(household.home())
    household.card(*CARD, ("2026-12-10", "PAYMENT THANK YOU", "", "70.00"))
    for at in (YES, REFUND, UNSURE):
        with pytest.raises(SurfaceError, match="has changed"):
            MoneyInForm().draft(household.conn, block["answers"][at]["values"])
    for values in ({}, {**block["answers"][YES]["values"], "answer": "maybe"}):
        with pytest.raises(SurfaceError, match="not one of the answers"):
            MoneyInForm().draft(household.conn, values)


def test_a_second_answer_to_the_same_money_is_refused_and_a_viewer_cannot_answer(
    household: Household,
) -> None:
    household.card(*CARD)
    (block,) = asking(household.home())
    world = household.world
    draft = MoneyInForm().draft(household.conn, block["answers"][REFUND]["values"])
    payload = dict(draft.payload)
    late = household.value("select id from membership where role = 'viewer'")
    assert late == world.viewer.id

    waiting = propose(household.conn, world.owner, household.root, draft.kind, payload, "r", "t", 1)
    assert approve(household.conn, KINDS, waiting, late, household.root).status != "done"
    assert household.value("select count(*) from txn where money_in_answer is not null") == 0
    assert world.apply(draft.kind, payload) == "applied"
    assert "settled since" in world.apply(draft.kind, {**payload, "answer": "yes"})
    assert household.value("select count(*) from category") == 0  # nothing half done


def test_a_card_payment_category_that_counted_is_left_out_and_the_card_says_so(
    household: Household,
) -> None:
    household.card(*CARD)
    household.conn.execute("insert into category (name) values ('Card payments')")
    (block,) = asking(household.home())
    draft = MoneyInForm().draft(household.conn, block["answers"][YES]["values"])
    kind = KINDS[draft.kind]
    assert kind.describe is not None
    said = kind.describe(household.conn, kind.payload_model.model_validate(draft.payload))
    assert ("Also", "everything under Card payments leaves every total") in said
    assert household.press(block, YES) == "applied"
    assert total(household.home()) == "$90.00"


def test_pay_that_is_paired_later_needs_no_question(household: Household) -> None:
    household.card(*CARD)
    chequing = "2026-12-03\tVISA PAYMENT\t500.00\t\t4500"
    summary = _import(household.settings, chequing.encode(), PROFILE, "Everyday", "checking")
    assert summary.transfers_paired == 1
    view = household.home()
    assert asking(view) == [] and total(view) == "$90.00"


def test_an_answer_in_words_says_what_it_did_not_count(household: Household) -> None:
    household.card(*CARD)
    reader = build_pack(household.settings, today=lambda: TODAY).agents[0].reader
    assert reader is not None
    reading = reader.read("How much did I spend in total in December 2026?", {})
    (measure,) = [field.value for field in reading.fields if field.name == "measure"]
    assert "not counted: 1 deposit you haven't named yet, $500.00 in all" in measure
    assert reading.sql is not None
    table = reader.run(reading.sql).table
    assert table is not None and Decimal(table.rows[0][0] or 0) == 90


def letter(household: Household) -> dict[str, Any]:
    surface = build_pack(household.settings, today=lambda: TODAY).surface
    assert surface is not None and surface.letter is not None
    return opened(surface.letter, household.root)


def words(view: Mapping[str, Any]) -> str:
    said = [piece for b in view["blocks"] if b["type"] == "paragraph" for piece in b["said"]]
    return "".join(piece if isinstance(piece, str) else piece["text"] for piece in said)


def test_the_letter_asks_first_then_gives_the_total_and_asks_again(household: Household) -> None:
    household.card(*CARD)
    view = letter(household)
    assert "$" not in words(view)
    (block,) = asking(view)
    assert block == asking(household.home())[0]
    surface = build_pack(household.settings, today=lambda: TODAY).surface
    assert surface is not None and surface.letter is not None
    rows = open_rows(surface.letter, PACK, block["question"], household.root, caller=CALLER)
    assert rows is not None and len(rows["table"]["rows"]) == 1
    assert household.press(block, UNSURE) == "applied"
    view = letter(household)
    assert "December has come to $90.00 so far." in words(view)
    (again,) = asking(view)
    assert "Until you know, it stays out of every total, and this asks again." in again["note"]
    assert household.press(again, YES) == "applied"
    assert asking(letter(household)) == []
