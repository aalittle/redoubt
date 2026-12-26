"""Two checks for odd charges: what they find, what they leave alone, and marking one expected."""

from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from household_finance.flags import EXPECTED, MONTHLY, TWICE, Flags
from household_finance.generator.household import build_clean
from household_finance.home import HomeScreen
from household_finance.letter import LetterScreen
from household_finance.reading import FinanceReader, Vocabulary
from household_finance.record import FinanceRecord
from household_finance.screens import ExpectedForm
from household_finance.spend import build_pack
from household_finance.stores import group_stores
from household_finance.unusual import (
    DOUBLE,
    RISE,
    Charge,
    Expected,
    double_charges,
    price_rises,
    store_of,
    unexpected,
)
from test_categorize import World
from test_categorize import world as old_world  # noqa: F401 -- a fixture is used by name

from redoubt.ask import Caller
from redoubt.cli import main
from redoubt.db.settings import DbSettings
from redoubt.screens import open_rows, open_screen
from redoubt.surface import Figure, Notices, SurfaceError
from redoubt.tools import Table, ToolResult

SINCE = date(2026, 11, 1)
TODAY = date(2026, 12, 23)


def charge(day: str, amount: str, store: str = "gym", account: str = "Visa") -> Charge:
    return Charge(date.fromisoformat(f"2026-{day}"), store, account, Decimal(amount))


# --- the same amount twice ---


def test_the_same_amount_twice_within_three_days_is_flagged() -> None:
    pair = [charge("12-05", "50"), charge("12-08", "50")]
    (flag,) = double_charges(pair, SINCE)
    assert (flag.kind, flag.store, flag.amount) == (DOUBLE, "gym", 50)
    assert list(flag.charges) == pair


@pytest.mark.parametrize(
    "other",
    [
        charge("12-09", "50"),  # four days
        charge("12-06", "50.01"),
        charge("12-06", "50", store="pool"),
        charge("12-06", "50", account="Chequing"),
    ],
)
def test_charges_that_only_look_alike_are_left_alone(other: Charge) -> None:
    assert double_charges([charge("12-05", "50"), other], SINCE) == []


def test_a_refund_settles_it_but_not_when_it_was_charged_three_times() -> None:
    pair = [charge("12-05", "50"), charge("12-05", "50")]
    back = charge("12-20", "-50")
    assert double_charges([*pair, back], SINCE) == []
    # A refund from before it is for something else.
    assert len(double_charges([*pair, charge("12-01", "-50")], SINCE)) == 1
    (flag,) = double_charges([*pair, charge("12-06", "50"), back], SINCE)
    assert len(flag.charges) == 3


def test_what_already_happened_there_before_is_a_habit_and_not_a_mistake() -> None:
    recent = [charge("12-05", "4.50"), charge("12-05", "4.50")]
    before = [charge("08-05", "4.50"), charge("08-06", "4.50")]
    assert double_charges([*before, *recent], SINCE) == []
    # A single one before says nothing: that is any subscription.
    assert len(double_charges([before[0], *recent], SINCE)) == 1
    # Twice in each of the two months that are looked at is worse, and not a habit.
    november = [charge("11-05", "4.50"), charge("11-05", "4.50")]
    assert len(double_charges([*november, *recent], SINCE)) == 2


# --- a regular charge that went up ---

STEADY = [charge("09-15", "16.49"), charge("10-15", "16.49"), charge("11-16", "16.49")]


def test_a_steady_monthly_charge_that_went_up_is_flagged() -> None:
    (flag,) = price_rises([*STEADY, charge("12-15", "18.99")], SINCE)
    assert (flag.kind, flag.before, flag.amount) == (RISE, Decimal("16.49"), Decimal("18.99"))


@pytest.mark.parametrize(
    "charges",
    [
        [*STEADY, charge("12-15", "16.49")],
        [*STEADY, charge("12-15", "15.00")],
        [*STEADY[1:], charge("12-15", "18.99")],  # two before it say little
        [*STEADY[:2], charge("11-16", "16.50"), charge("12-15", "18.99")],  # never the same
        [*STEADY, charge("11-20", "18.99")],  # not a month later, so something else
        [*STEADY, charge("12-01", "3.00"), charge("12-15", "18.99")],
    ],
)
def test_what_is_not_a_steady_monthly_charge_is_left_alone(charges: list[Charge]) -> None:
    assert price_rises(charges, SINCE) == []


def test_a_rise_is_shown_for_as_long_as_it_is_recent_and_still_there() -> None:
    old = [charge("07-15", "10"), charge("08-15", "10"), charge("09-15", "10")]
    up = [charge("10-15", "12"), charge("11-15", "12")]
    assert price_rises([*old, *up], date(2026, 10, 1))[0].charges[0].on == date(2026, 10, 15)
    assert price_rises([*old, *up], SINCE) == []
    # It came down again.
    assert price_rises([*old, up[0], charge("11-15", "10")], date(2026, 10, 1)) == []


def test_an_expected_charge_stays_quiet_and_only_that_one() -> None:
    flags = [
        *double_charges([charge("12-05", "50"), charge("12-05", "50")], SINCE),
        *price_rises([*STEADY, charge("12-15", "18.99")], SINCE),
    ]
    joined = store_of({"gym": ("GYM", "GYM CENTRAL")})
    fifty = Expected(DOUBLE, "gym central", Decimal(50), Decimal(50))  # its name before an import
    assert [f.kind for f in unexpected(flags, [fifty], joined)] == [RISE]
    same_price = Expected(DOUBLE, "gym", Decimal("18.99"), Decimal("18.99"))
    assert len(unexpected(flags, [same_price], joined)) == 2  # one reason does not cover the other


# --- how often they are right ---


def test_planted_ones_are_found_and_false_alarms_are_rare() -> None:
    """docs/evals.md has these numbers. No household here has either thing until it is planted. The
    two that are missed were refunded, and the alarm is two meals that came to the same."""
    today, since = date(2026, 12, 24), date(2026, 11, 1)
    alarms = found_twice = found_rise = 0
    for seed in range(300):
        rows = [r for r in build_clean(seed, today) if r.category != "Income"]
        # A pending row whose posted version has arrived is hidden, so no screen sees it.
        rows = [r for r in rows if r.status == "posted" or r.posted_on >= date(2026, 12, 21)]
        name = store_of(group_stores([r.description for r in rows]).spellings)
        charges = [
            Charge(r.posted_on, name(r.description), r.account, Decimal(-r.amount_cents) / 100)
            for r in rows
        ]
        alarms += len(double_charges(charges, since)) + len(price_rises(charges, since))

        recent = [c for c in charges if c.on >= since and c.amount > 0]
        again = recent[seed % len(recent)]
        copy = Charge(again.on + timedelta(days=seed % 4), again.store, again.account, again.amount)
        found = double_charges([*charges, copy], since)
        found_twice += any(again in flag.charges for flag in found)

        music = [c for c in charges if c.store.startswith("tunewave")]
        dearer = Charge(music[-1].on, music[-1].store, music[-1].account, Decimal("12.99"))
        raised = price_rises([*(c for c in charges if c != music[-1]), dearer], since)
        found_rise += any(flag.amount == dearer.amount for flag in raised)
    assert (alarms, found_twice, found_rise) == (1, 298, 300)


# --- on Home ---


def flags() -> Flags:
    def unused(_: str) -> ToolResult:
        raise AssertionError("this test runs no SQL")

    vocab = Vocabulary.from_names(["STREAMLY 123456", "GYM #1"], ["A"], ["Visa"])
    return Flags(FinanceReader(vocab, TODAY, unused), TODAY)


def table(*rows: tuple[str, ...]) -> ToolResult:
    return ToolResult(data={}, row_count=len(rows), table=Table(("x",), rows))


PRICES = table(
    ("2026-12-15", "STREAMLY 777777", "Visa", "posted", "1", "18.99"),
    *(
        (f"2026-{m}-15", "STREAMLY 123456", "Visa", "posted", "1", "16.49")
        for m in ("09", "10", "11")
    ),
)
PAIR = table(
    ("2026-12-06", "GYM #1", "Visa", "pending", "1", "50.00"),
    ("2026-12-05", "GYM #1", "Visa", "posted", "2", "50.00"),
)


def _said_on(*days: int) -> str:
    """How the days of one purchase, made again on each of these, are put into words."""
    rows = [(f"2026-12-{day:02}", "GYM", "Visa", "posted", "1", "50.00") for day in days]
    block = flags().block({TWICE: table(*rows), MONTHLY: table(), EXPECTED: table()})
    assert isinstance(block, Notices)
    return block.items[0].detail.partition(", to Visa")[0]


def test_home_says_why_each_one_was_flagged() -> None:
    block = flags().block({TWICE: PAIR, MONTHLY: PRICES, EXPECTED: table()})
    assert isinstance(block, Notices)
    rise, double = block.items
    assert rise.label == "STREAMLY went up by $2.50 a month"
    assert rise.detail == "From $16.49 to $18.99 on December 15. That is $30.00 more over a year."
    assert rise.question == MONTHLY and rise.values["cents"] == "1899"
    assert double.label == "GYM charged $50.00 twice"
    assert double.detail.startswith("On December 5 and December 6, to Visa.")
    assert _said_on(5, 5) == "Both on December 5" and _said_on(5, 5, 5) == "All on December 5"
    assert _said_on(5, 5, 6) == "On December 5 and December 6"
    assert _said_on(5, 6, 7) == "On December 5, December 6 and December 7"
    assert "still pending" in double.detail
    assert "Nothing else is." in flags().limit(block)


def test_a_check_that_could_not_be_made_never_reads_as_nothing_found() -> None:
    nothing = {TWICE: table(), MONTHLY: table(), EXPECTED: table()}
    assert flags().block(nothing) is None
    assert "Nothing was found." in flags().limit(None)
    for lost in nothing:
        block = flags().block({**nothing, lost: None})
        assert isinstance(block, Figure) and block.value == "Can't tell"
        assert "could not be done" in flags().limit(block)


# --- against Postgres ---


@pytest.fixture
def world(old_world: World) -> Iterator[World]:  # noqa: F811
    yield old_world


def test_one_marked_as_expected_stays_quiet_until_that_is_taken_back(
    world: World, built_settings: DbSettings, tmp_path: Path
) -> None:
    export = tmp_path / "more.tsv"
    lines = [
        *(f"2026-{m}-15\tSTREAMLY 12345{m}\t16.49\t\t4500********0000" for m in ("09", "10", "11")),
        "2026-12-15\tSTREAMLY 999999\t18.99\t\t4500********0000",
        "2026-12-05\tGYM CENTRAL\t50.00\t\t4500********0000",
        "2026-12-06\tGYM CENTRAL\t50.00\t\t4500********0000",
    ]
    export.write_text("\n".join(lines) + "\n")
    args = ["import", str(export), "--account", "Visa", "--profile", "card_debit_credit"]
    assert main(args) == 0

    def screen() -> HomeScreen:
        surface = build_pack(built_settings, today=lambda: TODAY).surface
        assert surface is not None and isinstance(surface.letter, LetterScreen)
        return surface.letter.home

    caller = Caller(uuid4(), "owner", "web", uuid4())

    def shown() -> list[dict[str, object]]:
        found = open_screen(screen(), "household_finance", world.traces, caller=caller)
        assert found["error"] is None and all(q["error"] is None for q in found["questions"])
        blocks = [b for b in found["view"]["blocks"] if b["type"] == "notices"]
        return blocks[0]["items"] if blocks else []

    rise, double = shown()
    assert rise["label"] == "STREAMLY went up by $2.50 a month"
    assert double["label"] == "GYM CENTRAL charged $50.00 twice"
    for question, count in ((TWICE, 2), (MONTHLY, 4), (EXPECTED, 0)):
        behind = open_rows(screen(), "household_finance", question, world.traces, caller=caller)
        assert behind is not None and len(behind["table"]["rows"]) == count

    values = double["values"]
    assert isinstance(values, dict)
    draft = ExpectedForm().draft(world.conn, values)
    payload = dict(draft.payload)
    assert world.apply(draft.kind, payload) == "applied"
    assert [item["label"] for item in shown()] == [rise["label"]]
    assert "already set" in world.apply(draft.kind, payload)

    # The Agent screen lists it, with the way to take it back.
    (taught,) = FinanceRecord().read(world.conn).taught
    assert taught.label == "50.00 at GYM CENTRAL is expected"
    undo = ExpectedForm().draft(world.conn, taught.values)
    assert world.apply(undo.kind, dict(undo.payload)) == "applied"
    assert len(shown()) == 2 and FinanceRecord().read(world.conn).taught == []


def test_the_form_refuses_what_is_not_a_charge(world: World) -> None:
    for values in ({}, {"store": "gym", "flag": DOUBLE, "cents": "x"}):
        with pytest.raises(SurfaceError, match="not a charge"):
            ExpectedForm().draft(world.conn, values)
