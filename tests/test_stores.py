"""Grouping the ways a bank writes one store, and not joining two. Issue #118."""

from decimal import Decimal

import pytest
from household_finance.demo import load_demo
from household_finance.generator.household import DEFAULT_SEED, EVAL_TODAY, build_clean
from household_finance.reading import FinanceReading, Vocabulary, build_sql, show_fields
from household_finance.spend import build_pack
from household_finance.stores import STORE_SQL, group_stores, store_name

from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings


@pytest.mark.parametrize(
    ("description", "name"),
    [
        ("BRIGHT BASKET #504", "bright basket"),
        ("SQ *Bright Basket", "bright basket"),
        ("POS PURCHASE  BRIGHT BASKET", "bright basket"),
        ("REFUND BRIGHTBASKET*133441", "brightbasket"),
        ("SOBEYS #412 REFUND", "sobeys"),
        ("7-ELEVEN #12", "7-eleven"),
        ("REFUND", "refund"),
        ("#12", "#12"),
        ("POSTMARK BOOKS", "postmark books"),
        ("SQUARE ONE", "square one"),
    ],
)
def test_the_name_without_what_the_bank_adds(description: str, name: str) -> None:
    assert store_name(description) == name


TOWN = ("SOBEYS", "SOBEYS HALIFAX", "TIM HORTONS", "TIM HORTONS HALIFAX")


@pytest.mark.parametrize(
    ("descriptions", "stores"),
    [
        (("COPPER KETTLE CAFE", "COPPER KETTLE CA", "COPPERKETTLECA*23"), {"copper kettle cafe"}),
        (("PEBBLE, PINE & CO", "PEBBLE,PINE&CO*34"), {"pebble, pine & co"}),
        (TOWN, {"sobeys", "tim hortons"}),
        # Two stores, each time.
        (("UBER", "UBER EATS"), {"uber", "uber eats"}),
        (("CANADIAN TIRE", "CANADIAN TIRE GAS", "COSTCO", "COSTCO GAS"), None),
        (("SOBEYS", "SOBEYS HALIFAX"), {"sobeys", "sobeys halifax"}),  # one is no evidence
        (("NORTHWOOD GRILL", "NORTHWOOD GRANITE", "NORTHWOOD GR"), None),  # it could be either
        (("BEST BU", "BEST BUTCHER"), None),  # too short to be sure
        (("AMZN MKTP", "AMAZON"), None),
    ],
)
def test_what_is_one_store(descriptions: tuple[str, ...], stores: set[str] | None) -> None:
    found = group_stores(descriptions).spellings
    assert set(found) == (stores or {d.lower() for d in descriptions})
    assert sorted(d for names in found.values() for d in names) == sorted(descriptions)


def test_the_reading_shows_what_a_name_covers_and_what_it_does_not() -> None:
    vocab = Vocabulary.from_names(["UBER", "SQ *UBER", "UBER #1", "UBER EATS"], [], [])
    fields = show_fields(
        FinanceReading(merchants=["uber"], excluded_merchants=["uber eats"]), vocab
    )
    shown = {f.name: f.value for f in fields}
    assert shown["merchants"] == "uber (not counted: uber eats)"
    vocab = Vocabulary.from_names(["COPPER KETTLE CAFE", "COPPERKETTLECA*1"], [], [])
    fields = show_fields(FinanceReading(merchants=["copper kettle cafe"]), vocab)
    assert ("merchants", "copper kettle cafe (2 ways the bank writes it)") in [
        (f.name, f.value) for f in fields
    ]


def test_every_row_of_a_store_is_counted(built_settings: DbSettings) -> None:
    """Against what the generator put in each category, for the stores that have one to
    themselves, and for all stores together."""
    rows = build_clean(DEFAULT_SEED, EVAL_TODAY)
    with built_settings.connect(APP_ROLE, autocommit=True) as conn:
        load_demo(conn, rows)
    reader = build_pack(built_settings, today=lambda: EVAL_TODAY).agents[0].reader
    assert reader is not None
    run = built_settings.connect("redoubt_ask")

    def total(where: str) -> Decimal:
        row = run.execute(f"select sum(spend) from ask.transactions where {where}".encode())
        found = row.fetchone()
        assert found is not None
        return found[0]

    for store, start in (
        ("Bright Basket", "bright"),
        ("Copper Kettle Cafe", "copper"),
        ("Pebble, Pine & Co", "pebble"),
        ("Warehouse of Wonders", "warehouse"),
        ("Golden Anchor Casino", "goldenanchor"),
    ):
        letters = "regexp_replace(lower(description), '^(sq |pos purchase|refund)|[^a-z]', '', 'g')"
        reading = reader.read(f"How much did I spend at {store}?", {})
        assert reading.sql is not None, reading.missing
        table = reader.run(reading.sql).table
        assert table is not None
        assert Decimal(str(table.rows[0][0])) == total(f"{letters} like '{start}%'"), store
        shown = {f.name: f.value for f in reading.fields}["merchants"]
        assert "ways the bank writes it" in shown and "not counted" not in shown

    listed = reader.read("top 50 stores all time", {})
    assert listed.sql is not None, listed.missing
    table = reader.run(listed.sql).table
    assert table is not None
    names = [str(row[0]) for row in table.rows]
    assert len(names) == len(set(names)) < 25 and "bright basket" in names
    assert sum(Decimal(str(row[1])) for row in table.rows) == total("true")
    run.close()


def test_more_names_than_one_query_returns(built_settings: DbSettings) -> None:
    rows = build_clean(DEFAULT_SEED, EVAL_TODAY)
    with built_settings.connect(APP_ROLE, autocommit=True) as conn:
        load_demo(conn, rows)
        letters = "translate(to_char(n, 'FM0000'), '0123456789', 'abcdefghij')"
        conn.execute(
            (
                "insert into txn (account_id, posted_on, amount_cents, status, raw_description,"
                " norm_description, import_batch, dedupe_key) select a.id, '2026-10-01', -100,"
                f" 'posted', {letters}, 'Shop ' || {letters}, b.id, 'n' || n"
                " from generate_series(1, 900) n, (select id from account limit 1) a,"
                " (select id from import_batch) b"
            ).encode()
        )
    reader = build_pack(built_settings, today=lambda: EVAL_TODAY).agents[0].reader
    assert reader is not None
    reading = reader.read("how much at shop aaja", {})
    assert reading.sql is not None and "'shop aaja'" in reading.sql


def test_the_database_reads_a_name_as_python_does(built_settings: DbSettings) -> None:
    texts = {row.description for row in build_clean(DEFAULT_SEED, EVAL_TODAY)}
    texts |= {"#12", "REFUND", "SQ *POS REFUND X 1", "7-ELEVEN 9 X9 Y", "*9A", "A*B 1C D", "POS 12"}
    with built_settings.connect("redoubt_ask") as conn:
        for text in texts:
            sql = f"select {STORE_SQL} from (values (%s)) as t(description)".replace("%'", "%%'")
            row = conn.execute(sql.encode(), (text,)).fetchone()
            assert row == (store_name(text),), text


def test_a_quote_in_a_name_stays_in_the_name() -> None:
    vocab = Vocabulary.from_names(["JOE'S BAR #1", "JOE'S BAR #2"], [], [])
    sql, _ = build_sql(FinanceReading(merchants=["joe's bar"]), vocab)
    assert sql is not None and "IN ('joe''s bar')" in sql
    vocab = Vocabulary.from_names(["JOE'S BAR AND GRILL", "JOE'S BAR AND GRI"], [], [])
    grouped, _ = build_sql(FinanceReading(kind="per_group", group_by="merchant"), vocab)
    assert grouped is not None and "('joe''s bar and gri', 'joe''s bar and grill')" in grouped
