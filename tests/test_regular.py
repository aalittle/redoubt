"""Regular payments: the rules, how often they are right, and the screen."""

import random
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from household_finance.reading import FinanceReader, Vocabulary
from household_finance.regular import Paid, Regular, find_at_busy_store, find_regular
from household_finance.regular_screen import MANY, NAMES, RegularScreen
from household_finance.spend import build_pack
from planted_payments import planted, seen, shopping
from test_model_categories import World
from test_model_categories import world as world

from redoubt.ask import Caller
from redoubt.db.settings import SUPERUSER
from redoubt.query_isolation import MAX_SQL_CHARS
from redoubt.screens import open_rows, open_screen

TODAY = date(2026, 12, 24)
MONTHS = [date(2026, month, 15) for month in range(1, 13)]


def paid(*prices: str, start: int = 0) -> list[Paid]:
    """One payment a month at these prices, from month `start` of 2026."""
    return [Paid(MONTHS[start + n], Decimal(price)) for n, price in enumerate(prices)]


def only(found: list[Regular]) -> Regular:
    (one,) = found
    return one


# --- the rules ---


def test_three_at_one_price_a_month_apart_are_regular() -> None:
    one = only(find_regular("gym", paid("40", "40", "40")))
    assert (one.every, one.one_price, one.cost, one.yearly) == ("month", True, 40, 480)
    assert find_regular("gym", paid("40", "40")) == []


def test_a_new_price_is_the_same_payment_and_the_latest_price_counts() -> None:
    for prices in (
        ("40", "40", "40", "45"),
        ("40", "45", "45", "45"),
        ("40", "40", "40", "45", "45", "45"),
    ):
        one = only(find_regular("gym", paid(*prices)))
        assert (len(one.payments), one.cost) == (len(prices), 45)
        assert one.changed is not None and one.changed[0] == 40
    # Three times the price is something else.
    assert only(find_regular("gym", paid("40", "40", "40", "120"))).cost == 40


def test_one_missing_month_does_not_end_it() -> None:
    payments = paid("40", "40", "40", "40", "40", "40", "40")
    del payments[3]
    assert len(only(find_regular("gym", payments)).payments) == 6


def test_a_bill_that_differs_needs_four_and_a_store_with_nothing_else() -> None:
    bill = paid("80", "120", "95.50", "60")
    one = only(find_regular("power", bill))
    assert (one.one_price, one.cost) == (False, Decimal("88.88"))
    assert find_regular("power", bill[:3]) == []
    assert find_regular("shop", [*bill, Paid(date(2026, 2, 3), Decimal(9))]) == []
    assert find_regular("shop", paid("5", "120", "95", "60")) == []


def test_two_subscriptions_at_one_store_are_two() -> None:
    both = [*paid("10", "10", "10", "10"), *paid("3", "3", "3", "3")]
    assert sorted(one.cost for one in find_regular("apps", both)) == [3, 10]
    twice = [*paid("10", "10", "10"), *paid("10", "10", "10")]
    assert [len(one.payments) for one in find_regular("apps", twice)] == [3, 3]


def test_buying_the_same_coffee_all_the_time_is_not_regular() -> None:
    days = [Paid(date(2026, 1, 1) + timedelta(days=3 * n), Decimal("4.50")) for n in range(60)]
    assert find_regular("cafe", days) == [] and find_at_busy_store("cafe", days) == []


def test_once_a_year_only_where_nothing_else_was_bought() -> None:
    fee = [Paid(date(2025, 3, 2), Decimal(99)), Paid(date(2026, 3, 1), Decimal(110))]
    one = only(find_regular("club", fee))
    assert (one.every, one.cost, one.yearly) == ("year", 110, 110)
    assert find_regular("club", [*fee, Paid(date(2025, 9, 9), Decimal(20))]) == []
    assert find_regular("club", [fee[0], Paid(date(2026, 3, 1), Decimal(200))]) == []


def test_stopped_and_new_are_measured_from_what_was_imported() -> None:
    one = only(find_regular("gym", paid("40", "40", "40", start=6)))  # July to September
    assert one.stopped(date(2026, 12, 1)) and not one.stopped(date(2026, 10, 15))
    assert one.new(date(2026, 1, 1), date(2026, 10, 15))
    assert not one.new(date(2026, 7, 1), date(2026, 10, 15))  # the file starts there
    assert not one.new(date(2026, 1, 1), date(2026, 12, 24))


# --- how often they are right ---


def test_planted_ones_are_found_and_false_alarms_are_rare() -> None:
    """docs/evals.md has these numbers."""
    alarms: Counter[str] = Counter()
    missed: list[str] = []
    for seed in range(300):
        rng = random.Random(seed)
        shops, regular = shopping(rng), planted(rng)
        alarms.update(one.every for found in seen(shops).values() for one in found)
        for name, (kind, payments) in regular.items():
            found = find_regular(name, payments)
            every = "year" if kind == "once a year" else "month"
            if [(one.every, len(one.payments)) for one in found] != [(every, len(payments))]:
                missed.append(f"{seed} {kind}")
        busiest = max(shops, key=lambda name: len(shops[name]))
        extra = regular["steady 0"][1]
        there = seen({busiest: [*shops[busiest], *extra]})[busiest]
        if not any(len(one.payments) >= len(extra) for one in there):
            missed.append(f"{seed} at a busy store")
    assert (missed, alarms) == ([], {"year": 19, "month": 3})


# --- the screen ---


def buy(world: World, store: str, *payments: tuple[date, str], account: str = "Visa") -> None:
    world.admin.execute(
        "insert into account (household_id, name, kind) select id, %s, 'other' from household"
        " where not exists (select 1 from account where name = %s)",
        (account, account),
    )
    for on, price in payments:
        world.admin.execute(
            "insert into txn (account_id, posted_on, amount_cents, raw_description,"
            " norm_description, dedupe_key, status, import_batch)"
            " select id, %s, %s, %s, %s, gen_random_uuid()::text, 'posted',"
            " (select id from import_batch) from account where name = %s",
            (on, -int(Decimal(price) * 100), store, store, account),
        )


def months(price: str, first: int, last: int) -> list[tuple[date, str]]:
    return [(MONTHS[n], price) for n in range(first - 1, last)]


CALLER = Caller(uuid4(), "owner", "web", uuid4())


def screen(world: World) -> RegularScreen:
    surface = build_pack(world.settings, today=lambda: TODAY).surface
    assert surface is not None
    return next(one for one in surface.screens if isinstance(one, RegularScreen))


def opened(world: World) -> dict[str, Any]:
    found = open_screen(screen(world), "household_finance", world.root, caller=CALLER)
    assert found["error"] is None and not any(q["error"] for q in found["questions"])
    return found["view"]


def listed(view: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        block["label"]: {row["label"]: row for row in block["rows"]}
        for block in view["blocks"]
        if block["type"] == "listing"
    }


@pytest.fixture
def filled(world: World) -> World:
    buy(world, "CORNER BAKERY", (date(2026, 1, 2), "7.00"), (date(2026, 12, 20), "8.00"))
    buy(world, "STREAMLY", *months("16.49", 2, 9), *months("18.99", 10, 12))
    buy(world, "GYM #12", *months("40.00", 3, 7))
    buy(world, "NEWS DAILY", *months("5.00", 10, 12))
    buy(world, "CLUB FEE", (date(2025, 5, 1), "90.00"), (date(2026, 5, 2), "90.00"))
    return world


def test_the_screen_says_what_is_paid_what_is_new_and_what_stopped(filled: World) -> None:
    view = opened(filled)
    # 18.99 x 12, 5 x 12 and 90. The gym is in no total.
    assert view["headline"] == "3 regular payments come to $377.88 a year"
    assert view["summary"] == "New: NEWS DAILY. Stopped in the last year: GYM."
    lists = listed(view)
    assert {label: list(rows) for label, rows in lists.items()} == {
        "Every month": ["STREAMLY", "NEWS DAILY"],
        "Once a year": ["CLUB FEE"],
        "Stopped in the last year": ["GYM"],
    }
    streamly = lists["Every month"]["STREAMLY"]
    assert streamly["value"] == "$18.99 a month"
    assert streamly["details"] == [
        "$227.88 over a year. Last paid December 15, 2026.",
        "Went up from $16.49 to $18.99 on October 15, 2026.",
    ]
    assert "Seen only twice" in lists["Once a year"]["CLUB FEE"]["details"][-1]


def test_each_one_opens_its_own_payments(filled: World) -> None:
    row = listed(opened(filled))["Every month"]["STREAMLY"]
    rows = open_rows(
        screen(filled), "household_finance", row["question"], filled.root, caller=CALLER
    )
    assert rows is not None and rows["error"] is None
    assert len(rows["table"]["rows"]) == 11
    assert {line[1] for line in rows["table"]["rows"]} == {"STREAMLY"}


@pytest.mark.parametrize(
    "asked",
    ["store_0123456789abcdef", "store_x", "", "stores'; drop table txn", "store_{}_1); select 1"],
)
def test_only_a_store_that_is_there_can_be_opened(filled: World, asked: str) -> None:
    known = listed(opened(filled))["Every month"]["STREAMLY"]["question"].split("_")[1]
    asked = asked.format(known)
    found = open_rows(screen(filled), "household_finance", asked, filled.root, caller=CALLER)
    assert found is None


def test_a_subscription_at_a_busy_store_opens_only_its_own_price(world: World) -> None:
    day = date(2026, 1, 1)
    often = [(day + timedelta(days=3 * n), f"{20 + n}.10") for n in range(MANY + 20)]
    buy(world, "BIG SHOP", *often, *months("9.99", 1, 12))
    row = listed(opened(world))["Every month"]["BIG SHOP"]
    assert row["value"] == "$9.99 a month"
    rows = open_rows(screen(world), "household_finance", row["question"], world.root, caller=CALLER)
    assert rows is not None and [line[-1] for line in rows["table"]["rows"]] == ["9.99"] * 12


def test_an_old_file_is_not_taken_for_a_payment_that_stopped(world: World) -> None:
    buy(world, "GYM", *months("40.00", 3, 7), account="Old card")
    assert list(listed(opened(world))) == ["Every month"]
    # Something newer from another account: the gym may have stopped, and nobody knows.
    buy(world, "CORNER BAKERY", (date(2026, 12, 20), "8.00"))
    view = opened(world)
    assert list(listed(view)) == ["May have stopped"]
    assert view["headline"] == "Nothing regular is still being paid"


def test_what_is_left_out_of_totals_is_not_regular(filled: World) -> None:
    filled.admin.execute("update txn set in_totals = false where norm_description = 'STREAMLY'")
    assert "STREAMLY" not in listed(opened(filled))["Every month"]


def test_an_empty_household_and_one_that_can_not_be_read(world: World) -> None:
    assert opened(world)["headline"] == "No regular payment found"
    with world.settings.connect(SUPERUSER, autocommit=True) as admin:
        admin.execute("drop view ask.store_matches")
    found = open_screen(screen(world), "household_finance", world.root, caller=CALLER)
    assert found["view"] is None and "db setup" in found["error"]


def test_a_question_with_no_answer_is_not_a_zero(filled: World) -> None:
    one = screen(filled)
    answers = {q.id: one.run(q.reading.sql or "") for q in one.questions()}
    assert one.draw({**answers, "stores": None}).headline == "Can't tell what is regular"
    assert "could not be looked at" in one.draw({**answers, "busy_stores": None}).limits[0]


def test_the_questions_fit_in_a_query_however_many_names_there_are() -> None:
    names = [f"{'X' * 60}{n:03}Q {way}" for n in range(300) for way in ("TORONTO", "OTTAWA")]
    reader = FinanceReader(
        Vocabulary.from_names(names, [], []), TODAY, lambda _: pytest.fail("no SQL")
    )
    one = RegularScreen(reader, TODAY, lambda _: pytest.fail("no SQL"))
    assert NAMES < MAX_SQL_CHARS
    assert all(len(q.reading.sql or "") < MAX_SQL_CHARS for q in one.questions())


def test_the_trace_names_the_screen(filled: World, tmp_path: Path) -> None:
    open_screen(screen(filled), "household_finance", tmp_path, caller=CALLER)
    (path,) = tmp_path.glob("*/*.jsonl")
    assert '"regular"' in path.read_text()
