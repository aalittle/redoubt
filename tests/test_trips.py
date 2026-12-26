"""Trips and projects: a purchase keeps its category, no total counts it twice, and Ask knows the
name."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from household_finance.kinds import KINDS
from household_finance.reading import FinanceReader, Vocabulary
from household_finance.screens import PurchaseTotalsForm
from household_finance.spend import build_pack
from household_finance.trip_forms import (
    AddTripForm,
    RemoveTripForm,
    TakeOutForm,
    TripDaysForm,
    TripPurchaseForm,
)
from household_finance.trips import (
    ADD,
    PUT,
    REMOVE,
    TAKE_OUT,
    TripPurchases,
    describe_put,
    describe_remove,
    find_trip,
    purchases_in,
    trips,
)
from household_finance.trips_screen import TRIPS, TripsScreen, trip_question
from test_categorize import World
from test_categorize import world as old_world  # noqa: F401 -- a fixture is used by name
from test_left_out import TODAY, rows, shown
from test_splits import answer, ask, by_category, split

from redoubt.cli import main
from redoubt.db.settings import DbSettings
from redoubt.surface import SurfaceError

SHOP = "MYSTERY SHOP"  # 99.00 of the 148.75 in test_categorize.LINES


@pytest.fixture
def world(old_world: World) -> Iterator[World]:  # noqa: F811
    added: dict[str, object] = {"names": ["Household", "Gifts", "Income"]}
    assert old_world.apply("add_category", added, rows=3) == "applied"
    items: object = [{"txn": str(old_world.txn(SHOP)), "was": None, "category": "Household"}]
    assert old_world.apply("set_category", {"items": items}) == "applied"
    add(old_world, "Lisbon")
    yield old_world


def add(world: World, name: str, first: str = "2026-12-01", last: str = "2026-12-31") -> None:
    draft = AddTripForm().draft(world.conn, {"name": name, "first": first, "last": last})
    assert world.apply(draft.kind, dict(draft.payload), 1) == "applied"


def put(world: World, *txns: UUID, trip: str = "Lisbon", kind: str = PUT) -> str:
    payload: dict[str, object] = {"trip": trip, "txns": [str(txn) for txn in txns]}
    return world.apply(kind, payload, len(txns))


def everything(world: World) -> list[UUID]:
    found = world.conn.execute("select id from txn where superseded_by is null order by id")
    return [row[0] for row in found.fetchall()]


def screen(settings: DbSettings) -> TripsScreen:
    surface = build_pack(settings, today=lambda: TODAY).surface
    assert surface is not None
    return next(one for one in surface.screens if isinstance(one, TripsScreen))


def test_a_purchase_in_a_trip_keeps_its_category_and_no_other_total_moves(
    world: World, built_settings: DbSettings
) -> None:
    before = by_category(built_settings)
    payload = TripPurchases(trip="lisbon", txns=[world.txn(SHOP)])
    card = dict(describe_put(world.conn, payload))
    assert card["Trip or project"] == "Lisbon" and card["Its total"] == "0.00, then 99.00"
    assert [value for label, value in card.items() if "Household" in label] == [f"{SHOP}, 99.00"]
    assert purchases_in(world.conn, trips(world.conn)[0]) == []  # a card changes nothing

    assert put(world, world.txn(SHOP), trip="lisbon") == "applied"
    assert by_category(built_settings) == before
    assert answer(world, built_settings, "What did the Lisbon trip cost?") == [["99.00"]]


def test_ask_the_page_and_the_rows_agree(world: World, built_settings: DbSettings) -> None:
    txns = everything(world)
    assert split(world, world.txn(SHOP), Gifts=3333) == "applied"
    assert put(world, *txns) == "applied"
    assert answer(world, built_settings, "How much did we spend in Lisbon?") == [["148.75"]]
    # A split purchase is one purchase, and all its parts are in the trip.
    assert answer(world, built_settings, "How many purchases in Lisbon?") == [[str(len(txns))]]
    assert answer(world, built_settings, "Gifts on the Lisbon trip") == [["33.33"]]

    page = screen(built_settings)
    (row,) = shown(world, page)["What each came to"]["rows"]
    assert (row["label"], row["value"]) == ("Lisbon", "$148.75")
    assert "Household $65.67" in row["details"][1] and "Gifts $33.33" in row["details"][1]
    assert row["details"][1].startswith(f"{len(txns)} purchases")
    behind = rows(world, page, trip_question("Lisbon"))
    at = behind["table"]["columns"].index("amount")
    assert sum(Decimal(one[at]) for one in behind["table"]["rows"]) == Decimal("148.75")


def test_the_button_on_a_row_takes_it_out(world: World, built_settings: DbSettings) -> None:
    assert put(world, *everything(world)) == "applied"
    behind = rows(world, screen(built_settings), trip_question("Lisbon"))
    action, at = behind["action"], behind["table"]["columns"].index("id")
    (row,) = [one for one in behind["table"]["rows"] if SHOP in one]
    values = {**action["values"], action["column"]: row[at]}
    draft = TakeOutForm().draft(world.conn, values)
    assert action["form"] == TAKE_OUT == draft.kind
    assert world.apply(draft.kind, dict(draft.payload), 1) == "applied"
    assert answer(world, built_settings, "What did the Lisbon trip cost?") == [["49.75"]]
    with pytest.raises(SurfaceError, match="not in it any more"):
        TakeOutForm().draft(world.conn, values)


def test_the_days_offer_each_category_and_nothing_goes_in_alone(world: World) -> None:
    (field,) = TripDaysForm().fields(world.conn)
    assert len(field.options) == 2  # Household, and what has no category
    chosen = next(option for option in field.options if "Household" in option)
    assert chosen == "Lisbon: Household, 1 purchase, 99.00"
    draft = TripDaysForm().draft(world.conn, {"purchases": chosen})
    assert purchases_in(world.conn, trips(world.conn)[0]) == []
    assert world.apply(draft.kind, dict(draft.payload), draft.affected_rows) == "applied"
    (field,) = TripDaysForm().fields(world.conn)
    assert not any("Household" in option for option in field.options)
    # Of another month, none of them is on its days. One by one still works.
    add(world, "Porto", "2025-01-01", "2025-01-09")
    (field,) = TripDaysForm().fields(world.conn)
    assert not any(option.startswith("Porto") for option in field.options)
    _, purchase = TripPurchaseForm().fields(world.conn)
    values = {"trip": "Porto", "purchase": purchase.options[0]}
    draft = TripPurchaseForm().draft(world.conn, values)
    assert world.apply(draft.kind, dict(draft.payload), 1) == "applied"


def test_a_purchase_is_in_one_trip_at_most(world: World) -> None:
    add(world, "Porto")
    assert put(world, world.txn(SHOP)) == "applied"
    assert "no other trip" in put(world, world.txn(SHOP), trip="Porto")
    assert "not in it any more" in put(world, world.txn(SHOP), trip="Porto", kind=TAKE_OUT)


def test_what_no_total_counts_cannot_go_in(world: World, built_settings: DbSettings) -> None:
    txn = world.txn(SHOP)
    out = PurchaseTotalsForm().draft(world.conn, {"id": str(txn), "count": "no"})
    assert world.apply(out.kind, dict(out.payload), 1) == "applied"
    assert "a total counts it" in put(world, txn)
    # Left out after it went in: it is in neither the total nor the rows, and the answer says so.
    back = PurchaseTotalsForm().draft(world.conn, {"id": str(txn), "count": "yes"})
    assert world.apply(back.kind, dict(back.payload), 1) == "applied"
    assert put(world, *everything(world)) == "applied"
    assert world.apply(out.kind, dict(out.payload), 1) == "applied"
    assert answer(world, built_settings, "What did the Lisbon trip cost?") == [["49.75"]]
    reader = build_pack(built_settings, today=lambda: TODAY).agents[0].reader
    assert isinstance(reader, FinanceReader)
    fields = {f.name: f.value for f in reader.read("What did the Lisbon trip cost?", {}).fields}
    assert "1 purchase you left out, $99.00" in fields["measure"]


def test_removing_a_trip_leaves_its_purchases_and_needs_what_was_seen(
    world: World, built_settings: DbSettings
) -> None:
    before = by_category(built_settings)
    empty = RemoveTripForm().draft(world.conn, {"trip": "Lisbon"})
    assert put(world, world.txn(SHOP)) == "applied"
    assert "changed since" in world.apply(empty.kind, dict(empty.payload), 1)
    draft = RemoveTripForm().draft(world.conn, {"trip": "Lisbon"})
    card = dict(describe_remove(world.conn, TripPurchases.model_validate(draft.payload)))
    assert card["What goes"] == "the name, and that 1 purchase in it"
    assert world.apply(REMOVE, dict(draft.payload), 2) == "applied"
    assert trips(world.conn) == [] and by_category(built_settings) == before
    assert ask(built_settings, "SELECT COUNT(*) FROM ask.transactions WHERE trip IS NOT NULL") == [
        (0,)
    ]


@pytest.mark.parametrize(
    ("name", "first", "last", "why"),
    [
        ("lisbon", "2026-01-01", "2026-01-02", "one named 'Lisbon' already"),
        ("Porto", "2026-01-02", "2026-01-01", "last day comes after"),
        ("Porto", "last week", "2026-01-01", "looks like 2026-10-03"),
        ("2026", "2026-01-01", "2026-01-02", "a letter in it"),
        ("x" * 41, "2026-01-01", "2026-01-02", "1 to 40"),
    ],
)
def test_a_name_that_cant_be_used(world: World, name: str, first: str, last: str, why: str) -> None:
    with pytest.raises(SurfaceError, match=why):
        AddTripForm().draft(world.conn, {"name": name, "first": first, "last": last})


def test_each_change_was_proposed_first(world: World) -> None:
    assert put(world, world.txn(SHOP)) == "applied"
    kinds = [
        row[0]
        for row in world.conn.execute(
            "select kind from proposal where kind = any(%s)", ([ADD, PUT],)
        )
    ]
    assert sorted(kinds) == [ADD, PUT] and {ADD, PUT, TAKE_OUT, REMOVE} <= set(KINDS)


def test_the_page_with_nothing_and_with_an_empty_trip(
    world: World, built_settings: DbSettings
) -> None:
    (row,) = shown(world, screen(built_settings))["What each came to"]["rows"]
    assert row["value"] == "$0.00" and row["details"][1] == "Nothing is in it yet."
    page = screen(built_settings)
    assert page.draw({q.id: None for q in page.questions()}).blocks == ()
    draft = RemoveTripForm().draft(world.conn, {"trip": "Lisbon"})
    assert world.apply(REMOVE, dict(draft.payload), 1) == "applied"
    page = screen(built_settings)
    view = page.draw({q.id: page.run(q.reading.sql or "") for q in page.questions()})
    assert view.headline == "No trips or projects yet"
    assert page.questions()[0].id == TRIPS


def test_the_commands_do_the_same(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(*words: str) -> str:
        code = main(["trip", *words, "--as", "owner"])
        said = capsys.readouterr()
        return said.out + said.err if code == 0 else f"failed: {said.out}{said.err}"

    assert "Lisbon  2026-12-01 to 2026-12-31  0 purchases  0.00" in run("list")
    txn = str(world.txn(SHOP))
    assert txn in run("find", "Lisbon") and txn in run("find", "Lisbon", "mystery")
    assert "no purchase with that" in run("find", "Lisbon", "nothing like it")
    assert "failed" in run("put", "Porto", txn)
    assert "approve" in run("put", "Lisbon", txn)
    assert "approve" in run("add", "Porto", "2026-01-01", "2026-01-04")
    assert "failed" in run("take", "Lisbon", txn)
    assert put(world, world.txn(SHOP)) == "applied"
    assert "1 purchases, 99.00 in all" in run("show", "Lisbon")
    assert "approve" in run("take", "Lisbon", txn) and "approve" in run("remove", "Lisbon")
    trip = find_trip(world.conn, "LISBON")
    assert trip is not None and len(purchases_in(world.conn, trip)) == 1


NAMES = ["LOBLAWS 1023", "STARBUCKS #7781", "COSTCO WHSE #1550", "TIM HORTONS #22", "PORTO WINES"]
CATEGORIES = ["Dining", "Groceries", "Income", "Gas"]
MADE = ["Lisbon", "Kitchen renovation", "May", "The Madeira trip", "Porto", "Starbucks", "Tim"]


def read(question: str, trips: list[str] | None = None) -> dict[str, str]:
    """The fields of the reading, or why there is none."""
    names = MADE if trips is None else trips
    vocab = Vocabulary.from_names(NAMES, CATEGORIES, ["Visa"], trips=names)
    reader = FinanceReader(vocab, TODAY, lambda _: pytest.fail("no SQL is run"))
    found = reader.read(question, {})
    if found.sql is None:
        return {"missing": "; ".join(found.missing)}
    return {field.name: field.value for field in found.fields}


@pytest.mark.parametrize(
    ("question", "trip", "others"),
    [
        ("What did the Lisbon trip cost?", "Lisbon", {}),
        ("What did our trip to Lisbon cost us?", "Lisbon", {}),
        ("How much did we spend on dining in Lisbon?", "Lisbon", {"categories": "Dining"}),
        ("How much did we spend in Lisbon on dining and gas?", "Lisbon", {}),
        ("What did Lisbon cost by category?", "Lisbon", {"group_by": "category"}),
        ("What did Madeira cost?", "The Madeira trip", {}),
        ("How much has the kitchen cost?", "Kitchen renovation", {}),
        ("What did Lisbon and Madeira cost together?", "Lisbon, The Madeira trip", {}),
        ("What did the May trip cost?", "May", {}),
        ("How much on groceries in May?", "any", {"categories": "Groceries"}),
        ("What did the Porto trip cost?", "Porto", {"merchants": "any"}),
        ("How much at Starbucks?", "any", {"merchants": "starbucks"}),
        ("How much at Tim Hortons?", "any", {"merchants": "tim hortons"}),
        ("How much on the Lisbon trip except dining?", "Lisbon", {"excluded_categories": "Dining"}),
        ("How much did I spend on my Costco trips?", "any", {"merchants": "costco whse"}),
    ],
)
def test_ask_reads_the_name(question: str, trip: str, others: dict[str, str]) -> None:
    fields = read(question)
    assert "missing" not in fields, fields
    assert fields["trips"] == trip and {name: fields[name] for name in others} == others


@pytest.mark.parametrize(
    ("question", "why"),
    [
        ("How much did we spend in Porto?", "may be a trip or a store"),
        ("How much did we spend on groceries without the Lisbon trip?", "can't be left out"),
        ("How much did we spend on dining before the Lisbon trip?", "can't be left out"),
        ("How much on groceries and the Lisbon trip?", "in a list"),
        ("Did Lisbon or Madeira cost more?", "in a list"),
        ("How much more did Lisbon cost than Madeira?", "compared"),
        ("What percent of the Lisbon trip was dining?", "can't be in a comparison, a share"),
        ("How much did we spend on dining on our trip?", "which trip is meant"),
        ("How much did we spend on dining on the Paris trip?", "which trip is meant"),
        ("What did the Paris trip cost?", "found no category"),
    ],
)
def test_ask_declines_what_it_might_misread(question: str, why: str) -> None:
    assert why in read(question).get("missing", "it was answered"), read(question)


def test_without_trips_a_question_is_read_as_before() -> None:
    question = "How much did we spend on dining on our trip?"
    assert read(question, [])["categories"] == "Dining"


def test_a_name_from_a_person_stays_data(world: World, built_settings: DbSettings) -> None:
    """A quote in the name reaches the SQL as a quote."""
    add(world, "Mum's 60th' OR 1=1 --")
    assert put(world, world.txn(SHOP), trip="Mum's 60th' OR 1=1 --") == "applied"
    page = screen(built_settings)
    behind = rows(world, page, trip_question("Mum's 60th' OR 1=1 --"))
    assert len(behind["table"]["rows"]) == 1


def test_migrations_have_no_gap() -> None:
    folder = Path(__file__).parents[1] / "examples/household_finance/migrations"
    numbers = sorted(int(path.name[:4]) for path in folder.glob("*.sql"))
    assert numbers == list(range(numbers[0], numbers[0] + len(numbers)))
