"""One purchase split between categories: it adds up, it is counted once, and what is refused."""

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from household_finance.categorize import propose
from household_finance.home import BY_MONTH, HomeScreen
from household_finance.kinds import SetCategoryTotals, describe_set_category_totals
from household_finance.reading import FinanceReader, FinanceReading, build_sql
from household_finance.screens import PurchaseTotalsForm, SplitForm, UnsplitForm
from household_finance.spend import READ_ROLE, build_pack
from household_finance.splits import (
    SplitPurchase,
    UnsplitPurchase,
    describe_split,
    describe_unsplit,
    find_purchase,
    labels,
    split_now,
    to_cents,
)
from test_categorize import World
from test_categorize import world as old_world  # noqa: F401 -- a fixture is used by name
from test_left_out import CALLER, TODAY, rows, shown, surface

from redoubt.approvals import ProposalError
from redoubt.ask import run_reading
from redoubt.cli import main
from redoubt.db.settings import DbSettings
from redoubt.surface import SurfaceError

SHOP = "MYSTERY SHOP"  # 99.00 of the 148.75 in test_categorize.LINES
Rows = list[tuple[object, ...]]


@pytest.fixture
def world(old_world: World) -> Iterator[World]:  # noqa: F811
    added: dict[str, object] = {"names": ["Household", "Gifts", "Pets", "Income"]}
    assert old_world.apply("add_category", added, rows=4) == "applied"
    txn = str(old_world.txn(SHOP))
    items: object = [{"txn": txn, "was": None, "category": "Household"}]
    assert old_world.apply("set_category", {"items": items}) == "applied"
    yield old_world


def split(world: World, txn: UUID, **cents: int) -> str:
    parts = [{"category": name, "cents": amount} for name, amount in cents.items()]
    return world.apply("split_purchase", {"txn": str(txn), "parts": parts}, len(parts))


def ask(settings: DbSettings, sql: str) -> Rows:
    with settings.connect(READ_ROLE) as conn:
        return conn.execute(sql.encode()).fetchall()


def by_category(settings: DbSettings) -> dict[object, object]:
    sql = "SELECT category, SUM(spend) FROM ask.transactions GROUP BY 1"
    return {row[0]: row[1] for row in ask(settings, sql)}


def answer(world: World, settings: DbSettings, question: str) -> list[list[str | None]]:
    analyst = build_pack(settings, today=lambda: TODAY).agents[0]
    assert analyst.reader is not None
    found, _ = run_reading(question, analyst, analyst.reader, [], world.traces, caller=CALLER)
    assert found.result is not None and found.result.table is not None, found
    return [list(row) for row in found.result.table.rows]


def test_the_parts_and_the_rest_add_up_to_the_banks_amount(
    world: World, built_settings: DbSettings
) -> None:
    txn = world.txn(SHOP)
    before = by_category(built_settings)
    payload = SplitPurchase.model_validate(
        {"txn": txn, "parts": [{"category": "Gifts", "cents": 3333}]}
    )
    card = dict(describe_split(world.conn, payload))
    assert card["Gifts"] == "33.33" and card["Household, what is left"] == "65.67"
    assert card["Spending in December 2026"] == "stays the same"
    assert by_category(built_settings) == before  # a card changes nothing

    assert split(world, txn, Gifts=3333) == "applied"
    assert by_category(built_settings) == {
        None: Decimal("49.75"),
        "Household": Decimal("65.67"),
        "Gifts": Decimal("33.33"),
    }
    # The bank's own line is as it was.
    row = world.conn.execute("select amount_cents from txn where id = %s", (txn,)).fetchone()
    assert row == (-9900,)
    parts = ask(built_settings, "SELECT part_of, id FROM ask.transactions WHERE part_of > 0")
    assert parts == [(Decimal("99.00"), txn)] * 2

    # A second one takes from what is left, and all of it is taken back at once.
    assert split(world, txn, Pets=1000) == "applied"
    assert by_category(built_settings)["Household"] == Decimal("55.67")
    (purchase,) = split_now(world.conn)
    assert purchase.rest == 5567
    draft = UnsplitForm().draft(world.conn, {"purchase": next(iter(labels([purchase])))})
    back = dict(describe_unsplit(world.conn, UnsplitPurchase.model_validate(draft.payload)))
    assert back["No longer under Gifts"] == "33.33"
    assert back["All of it under Household"] == "99.00"
    assert world.apply(draft.kind, dict(draft.payload), draft.affected_rows) == "applied"
    assert by_category(built_settings) == before and split_now(world.conn) == []


def test_every_total_counts_the_parts_and_one_purchase_stays_one(
    world: World, built_settings: DbSettings
) -> None:
    questions = [
        "How much did I spend in total in December 2026?",
        "How many purchases did I make in December 2026?",
        "What was my average purchase at Mystery Shop in December 2026?",
        "What was my largest purchase at Mystery Shop in December 2026?",
        "What was my smallest purchase at Mystery Shop in December 2026?",
        "How many purchases over $50 did I make in December 2026?",
    ]
    before = [answer(world, built_settings, question) for question in questions]
    # The largest part is under $50, and the smallest is under the smallest purchase.
    assert split(world, world.txn(SHOP), Gifts=4950, Pets=100) == "applied"
    after = [answer(world, built_settings, question) for question in questions]
    assert after == before
    assert before[0] == [["148.75"]] and before[1] == [["4"]] and before[5] == [["1"]]
    (gifts,) = answer(world, built_settings, "How much did I spend on Gifts in December 2026?")
    assert gifts == ["49.50"]

    home = surface(built_settings).screens[0]
    assert isinstance(home, HomeScreen)
    assert shown(world, home)["December so far"]["value"] == "$148.75"
    behind = rows(world, home, BY_MONTH)["table"]
    named = [row for row in behind["rows"] if any(SHOP in str(cell) for cell in row)]
    assert len(named) == 3
    assert all(any("(part of 99.00)" in str(cell) for cell in row) for row in named)


def test_a_split_charge_is_still_one_charge(world: World, built_settings: DbSettings) -> None:
    sql = "SELECT id, amount, spend FROM ask.charges ORDER BY id"
    before = ask(built_settings, sql)
    split(world, world.txn(SHOP), Gifts=4000)
    assert ask(built_settings, sql) == before and len(before) == 4


def test_the_amount_asked_about_is_the_whole_purchase(
    world: World, built_settings: DbSettings
) -> None:
    split(world, world.txn(SHOP), Gifts=4000)
    analyst = build_pack(built_settings, today=lambda: TODAY).agents[0]
    assert isinstance(analyst.reader, FinanceReader)
    reading = FinanceReading(categories=["Gifts"], min_amount=Decimal(50), kind="total")
    sql, _ = build_sql(reading, analyst.reader.vocab)
    assert sql is not None and ask(built_settings, sql) == [(Decimal("40.00"),)]


def test_a_part_counts_as_its_category_does(world: World, built_settings: DbSettings) -> None:
    world.apply("set_category_totals", {"category": "Gifts", "in_totals": False})
    txn = world.txn(SHOP)
    payload = SplitPurchase.model_validate(
        {"txn": txn, "parts": [{"category": "Gifts", "cents": 4000}]}
    )
    card = dict(describe_split(world.conn, payload))
    assert card["Spending in December 2026"] == "goes down by 40.00"
    split(world, txn, Gifts=4000)
    total = "SELECT SUM(spend) FROM ask.transactions"
    assert ask(built_settings, total) == [(Decimal("108.75"),)]
    # The card for a whole category counts the parts in it, and what is left of what it was in.
    for category, amount in (("Gifts", "40.00"), ("Household", "59.00")):
        change = SetCategoryTotals(category=category, in_totals=category == "Gifts")
        text = str(describe_set_category_totals(world.conn, change))
        assert amount in text and "99.00" not in text


def test_what_is_refused(world: World) -> None:
    txn = world.txn(SHOP)

    def why(**cents: int) -> str:
        """Refused when it is approved, whatever it said when it was proposed."""
        message = split(world, txn, **cents)
        assert world.count("txn_part") == before, message
        return message

    before = 0
    assert "must come to less than 99.00" in why(Gifts=9900)
    assert "must come to less than 99.00" in why(Gifts=5000, Pets=4900)
    assert "no category named" in why(Nope=100)
    assert "can't be income" in why(Income=100)
    assert "under Household already" in why(Household=100)
    for change, undo in [
        ("status = 'pending'", "status = 'posted'"),
        ("transfer_pair_id = gen_random_uuid()", "transfer_pair_id = null"),
        ("in_totals = false", "in_totals = true"),
        ("amount_cents = 9900", "amount_cents = -9900"),
        (f"superseded_by = '{world.txn('CORNER BAKERY')}'", "superseded_by = null"),
    ]:
        world.conn.execute(f"update txn set {change} where id = %s".encode(), (txn,))
        assert "only a purchase that has posted" in why(Gifts=100), change
        world.conn.execute(f"update txn set {undo} where id = %s".encode(), (txn,))

    assert split(world, txn, Gifts=5000) == "applied"
    before = 1
    assert "under Gifts already" in why(Gifts=100)
    assert "must come to less than 49.00" in why(Pets=4900)
    # What the person saw is not what is there any more.
    stale = {"txn": str(txn), "parts": [{"category": "Gifts", "cents": 1}]}
    assert "has changed since" in world.apply("unsplit_purchase", stale)
    with pytest.raises(SurfaceError, match="split"):
        PurchaseTotalsForm().draft(world.conn, {"id": str(txn), "count": "no"})
    assert "split" in world.apply("set_purchase_totals", {"txn": str(txn), "in_totals": False})
    assert world.count("txn_part") == before
    assert find_purchase(world.conn, uuid4()) is None


def test_the_form_proposes_and_says_what_is_wrong(world: World) -> None:
    form = SplitForm()
    fields = {field.name: field for field in form.fields(world.conn)}
    (label,) = [one for one in fields["purchase"].options or () if SHOP in one]
    assert "Income" not in (fields["category"].options or ())
    values = {"purchase": label, "category": "Gifts", "amount": "$12.5"}
    draft = form.draft(world.conn, values)
    assert draft.payload["parts"] == [{"category": "Gifts", "cents": 1250}]
    assert UnsplitForm().fields(world.conn) == []  # nothing to take back
    for wrong, said in [
        ({"amount": "lots"}, "not an amount"),
        ({"amount": "99"}, "must come to less than"),
        ({"category": "Nope"}, "choose a category"),
        ({"category": "Household"}, "already"),
        ({"purchase": "another"}, "not in the list"),
    ]:
        with pytest.raises(SurfaceError, match=said):
            form.draft(world.conn, {**values, **wrong})
    with pytest.raises(SurfaceError, match="not split any more"):
        UnsplitForm().draft(world.conn, {"purchase": label})


@pytest.mark.parametrize("text", ["", "0", "-5", "1.234", "1,2", "5 dollars", "1e3", "٣"])
def test_an_amount_that_is_not_one(text: str) -> None:
    with pytest.raises(ValueError):
        to_cents(text)


def test_amounts() -> None:
    assert [to_cents(t) for t in ("24.50", "$12", "1,234.5", " 7 ")] == [2450, 1200, 123450, 700]


def test_the_commands(
    world: World, built_settings: DbSettings, capsys: pytest.CaptureFixture[str]
) -> None:
    txn = str(world.txn(SHOP))

    def run(*argv: str, code: int = 0) -> str:
        capsys.readouterr()
        assert main(["split", *argv, "--as", "owner"]) == code
        out = capsys.readouterr()
        return out.out + out.err

    def approve_it(out: str) -> None:
        number = out.partition("redoubt approve ")[2].split()[0]
        assert main(["approve", number, "--as", "owner"]) == 0

    assert txn in run("find", "mystery")
    assert "No purchase that can be split" in run("find", "%")  # a sign in a name, not a wildcard
    assert "No purchase is split" in run("list")
    approve_it(run("add", txn, "Gifts", "20", "Pets", "5.25"))
    listed = run("list")
    assert "20.00  Gifts" in listed and "73.75  Household, what is left" in listed
    approve_it(run("undo", txn))
    assert "No purchase is split" in run("list")
    for wrong, said in [
        (("add", txn, "Gifts"), "CATEGORY AMOUNT"),
        (("add", txn, "Gifts", "1", "Gifts", "2"), "listed twice"),
        (("add", txn, "Gifts", "x"), "not an amount"),
        (("add", txn, "Gifts", "99"), "must come to less than"),
        (("undo", txn), "is not split"),
    ]:
        assert said in run(*wrong, code=1)


def test_a_viewer_may_not(world: World) -> None:
    parts = [{"category": "Gifts", "cents": 100}]
    payload: dict[str, object] = {"txn": str(world.txn(SHOP)), "parts": parts}
    with pytest.raises(ProposalError):
        propose(world.conn, world.viewer, world.traces, "split_purchase", payload, "r", "test", 1)
    assert world.count("txn_part") == 0
