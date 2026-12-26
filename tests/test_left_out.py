"""One purchase left out of every total: who may, what is refused, and that every screen agrees."""

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from household_finance.home import BY_MONTH, HomeScreen
from household_finance.kinds import SetPurchaseTotals, describe_set_purchase_totals
from household_finance.left_out import LEFT_OUT
from household_finance.letter import LetterScreen
from household_finance.screens import PurchaseTotalsForm
from household_finance.spend import build_pack
from household_finance.year import YearScreen
from test_categorize import World
from test_categorize import world as old_world  # noqa: F401 -- a fixture is used by name

from redoubt.ask import Caller, run_reading
from redoubt.db.settings import DbSettings
from redoubt.screens import open_rows, open_screen
from redoubt.surface import PackSurface, Screen, SurfaceError

TODAY = date(2026, 12, 23)
CALLER = Caller(uuid4(), "owner", "web", uuid4())
SHOP = "MYSTERY SHOP"  # 99.00 of the 148.75 in test_categorize.LINES


@pytest.fixture
def world(old_world: World) -> Iterator[World]:  # noqa: F811
    yield old_world


def surface(settings: DbSettings) -> PackSurface:
    found = build_pack(settings, today=lambda: TODAY).surface
    assert found is not None
    return found


def home_of(settings: DbSettings) -> HomeScreen:
    letter = surface(settings).letter
    assert isinstance(letter, LetterScreen)
    return letter.home


def shown(world: World, screen: Screen) -> dict[str, dict[str, Any]]:
    found = open_screen(screen, "household_finance", world.traces, caller=CALLER)
    assert found["error"] is None and not any(q["error"] for q in found["questions"])
    return {b["label"]: b for b in found["view"]["blocks"] if "label" in b}


def rows(world: World, screen: Screen, question: str) -> dict[str, Any]:
    found = open_rows(screen, "household_finance", question, world.traces, caller=CALLER)
    assert found is not None and found["error"] is None
    return found


def test_home_year_and_ask_agree_and_it_can_be_undone(
    world: World, built_settings: DbSettings
) -> None:
    def december() -> list[tuple[str, str]]:
        """(the total, what is said beside it) on Home, on Year and in an answer."""
        home, year = home_of(built_settings), surface(built_settings).screens[0]
        assert isinstance(year, YearScreen)
        tile = shown(world, home)["December so far"]
        month = shown(world, year)["Each month"]["points"][-1]
        analyst = build_pack(built_settings, today=lambda: TODAY).agents[0]
        assert analyst.reader is not None
        asked = "How much did I spend in total in December 2026?"
        answer, _ = run_reading(asked, analyst, analyst.reader, [], world.traces, caller=CALLER)
        assert answer.result is not None and answer.result.table is not None
        total = f"${Decimal(answer.result.table.rows[0][0] or 0):,.2f}"
        fields = {f.name: f.value for f in answer.reading.fields} if answer.reading else {}
        return [
            (tile["value"], tile["note"].partition("Without ")[2]),
            (month["value"], ""),
            (total, fields["measure"].partition("; not counted: ")[2]),
        ]

    assert december() == [("$148.75", ""), ("$148.75", ""), ("$148.75", "")]

    # The button on a row sends the row's id, with what its question says.
    home = home_of(built_settings)
    behind = rows(world, home, BY_MONTH)
    at, action = behind["table"]["columns"].index(behind["action"]["column"]), behind["action"]
    (row,) = [r for r in behind["table"]["rows"] if SHOP in r]
    draft = PurchaseTotalsForm().draft(world.conn, {**action["values"], action["column"]: row[at]})
    payload = SetPurchaseTotals.model_validate(draft.payload)
    card = dict(describe_set_purchase_totals(world.conn, payload))
    assert card["Purchase"] == SHOP and card["Spending in December 2026"] == "goes down by 99.00"
    assert december()[0][0] == "$148.75"  # nothing is changed by asking
    assert world.apply(draft.kind, dict(draft.payload)) == "applied"

    said = "1 purchase you left out, $99.00 in all"
    assert december() == [("$49.75", said), ("$49.75", ""), ("$49.75", said)]
    home = home_of(built_settings)
    assert shown(world, home)["Left out by you"]["value"] == "$99.00"

    back = rows(world, home, LEFT_OUT)
    at, action = back["table"]["columns"].index("id"), back["action"]
    values = {**action["values"], "id": back["table"]["rows"][0][at]}
    undo = PurchaseTotalsForm().draft(world.conn, values)
    assert world.apply(undo.kind, dict(undo.payload)) == "applied"
    assert december() == [("$148.75", ""), ("$148.75", ""), ("$148.75", "")]
    assert "already counted" in world.apply(undo.kind, dict(undo.payload))


def test_leaving_out_its_category_too_does_not_say_it_twice(
    world: World, built_settings: DbSettings
) -> None:
    world.apply("add_category", {"names": ["Gifts"]})
    txn = str(world.txn(SHOP))
    world.apply("set_category", {"items": [{"txn": txn, "was": None, "category": "Gifts"}]})
    world.apply("set_purchase_totals", {"txn": txn, "in_totals": False})
    world.apply("set_category_totals", {"category": "Gifts", "in_totals": False})
    home = home_of(built_settings)
    assert "Without" not in shown(world, home)["December so far"]["note"]


def test_what_no_total_counts_or_may_still_change_is_refused(world: World) -> None:
    txn = world.txn(SHOP)

    def refused() -> str:
        with pytest.raises(SurfaceError) as error:
            PurchaseTotalsForm().draft(world.conn, {"id": str(txn), "count": "no"})
        # Approving a proposal that was made before gives the same reason.
        message = world.apply("set_purchase_totals", {"txn": str(txn), "in_totals": False})
        assert str(error.value) in message
        return message

    def set_to(change: str, back: str) -> str:
        world.conn.execute(f"update txn set {change} where id = %s".encode(), (txn,))
        try:
            return refused()
        finally:
            world.conn.execute(f"update txn set {back} where id = %s".encode(), (txn,))

    assert "still pending" in set_to("status = 'pending'", "status = 'posted'")
    pair = "transfer_pair_id = gen_random_uuid()"
    assert "between your own accounts" in set_to(pair, "transfer_pair_id = null")
    world.apply("add_category", {"names": ["Income"]})
    income = "category_id = (select id from category where name = 'Income')"
    assert "income" in set_to(income, "category_id = null")
    with pytest.raises(SurfaceError, match="no such purchase"):
        PurchaseTotalsForm().draft(world.conn, {"id": str(uuid4()), "count": "no"})
    with pytest.raises(SurfaceError, match="not a transaction id"):
        PurchaseTotalsForm().draft(world.conn, {"id": "x"})
