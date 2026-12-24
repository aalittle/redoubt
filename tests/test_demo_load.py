"""`redoubt demo-load` and the helper columns on ask.transactions. Needs Postgres."""

from collections import Counter
from decimal import Decimal

import psycopg
import pytest
from household_finance.demo import (
    DemoLoadError,
    load_demo,
    pair_transfers,
    superseded_pending,
)
from household_finance.generator.household import DEFAULT_SEED, EVAL_TODAY, build_clean

from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings

ROWS = build_clean(DEFAULT_SEED, EVAL_TODAY)


# --- pure helpers: no database ---


def test_every_two_sided_transfer_is_paired_and_the_one_sided_ones_are_not() -> None:
    pairs = pair_transfers(ROWS)
    paired = Counter(ROWS[index].description for index in pairs)
    assert paired["TRANSFER TO SAVINGS"] == paired["TRANSFER FROM CHEQUING"] > 0
    assert paired["VISA PAYMENT"] == paired["PAYMENT THANK YOU"] > 0
    assert "TRANSFER TO EXT ACCOUNT" not in paired
    assert all(count == 2 for count in Counter(pairs.values()).values())


def test_pending_rows_are_replaced_only_by_their_posted_version() -> None:
    replaced = superseded_pending(ROWS)
    pending = [index for index, row in enumerate(ROWS) if row.status == "pending"]
    assert len(replaced) == len(pending) - 3  # the three still-pending purchases have no match
    for pending_index, posted_index in replaced.items():
        assert ROWS[posted_index].amount_cents == ROWS[pending_index].amount_cents
        assert ROWS[posted_index].posted_on > ROWS[pending_index].posted_on


# --- against Postgres ---


@pytest.fixture
def loaded(built_settings: DbSettings) -> DbSettings:
    with built_settings.connect(APP_ROLE) as conn:
        assert load_demo(conn, ROWS) == len(ROWS)
    return built_settings


def test_household_is_synthetic_from_the_start(loaded: DbSettings) -> None:
    with loaded.connect(APP_ROLE) as conn:
        assert conn.execute(b"select data_origin from household").fetchall() == [("synthetic",)]


def test_a_second_load_refuses_and_changes_nothing(loaded: DbSettings) -> None:
    with loaded.connect(APP_ROLE) as conn:
        before = conn.execute(b"select count(*) from txn").fetchone()
        with pytest.raises(DemoLoadError, match="already exists"):
            load_demo(conn, ROWS)
        assert conn.execute(b"select count(*) from txn").fetchone() == before


def test_refuses_when_a_real_household_exists(built_settings: DbSettings) -> None:
    with built_settings.connect(APP_ROLE) as conn:
        conn.execute(b"insert into household (name) values ('Real')")
        conn.commit()
        with pytest.raises(DemoLoadError):
            load_demo(conn, ROWS)
        assert conn.execute(b"select count(*) from txn").fetchone() == (0,)


def test_spend_follows_the_rule_for_each_kind_of_row(loaded: DbSettings) -> None:
    with loaded.connect("redoubt_ask") as conn:
        rows = conn.execute(
            b"select description, category, amount, spend, is_transfer from ask.transactions"
        ).fetchall()
    for description, category, amount, spend, is_transfer in rows:
        if is_transfer or category == "Income":
            assert spend == 0, description
        elif description == "INTEREST PAID":
            assert (amount > 0, spend) == (True, 0)  # not a refund (#122)
        else:
            assert spend == -amount, description
    by_kind = {
        "purchase": [r for r in rows if r[0].startswith("BRIGHT BASKET")],
        "refund": [r for r in rows if r[0].startswith("REFUND")],
        "one-sided transfer": [r for r in rows if r[0] == "TRANSFER TO EXT ACCOUNT"],
        "interest": [r for r in rows if r[0] == "INTEREST PAID"],
    }
    assert by_kind["interest"]
    assert all(r[3] > 0 for r in by_kind["purchase"]) and by_kind["purchase"]
    assert all(r[3] < 0 for r in by_kind["refund"]) and by_kind["refund"]
    # Money that left for an account nobody imported is spending, not a transfer.
    assert all(r[3] == Decimal("400.00") for r in by_kind["one-sided transfer"])


def test_only_money_coming_into_savings_stops_counting(loaded: DbSettings) -> None:
    """The rule goes by the account and the direction, not by the words a bank uses."""
    with loaded.connect(APP_ROLE) as conn:
        conn.execute(
            b"update txn set norm_description = 'DEPOSIT INT', amount_cents = 250"
            b" where norm_description = 'INTEREST PAID'"
        )
        account = conn.execute(b"select id from account where kind = 'savings'").fetchone()
        assert account is not None
        conn.execute(
            b"insert into txn (account_id, posted_on, amount_cents, status, raw_description,"
            b" norm_description, import_batch, dedupe_key)"
            b" select %s, '2026-10-05', -900, 'posted', 'FEE', 'ACCOUNT FEE', import_batch, 'fee'"
            b" from txn limit 1",
            account,
        )
    with loaded.connect("redoubt_ask") as conn:
        renamed = conn.execute(
            b"select distinct spend from ask.transactions where description = 'DEPOSIT INT'"
        ).fetchall()
        fee = conn.execute(
            b"select spend from ask.transactions where description = 'ACCOUNT FEE'"
        ).fetchall()
    assert renamed == [(Decimal("0"),)]
    assert fee == [(Decimal("9.00"),)]


def test_the_read_role_sees_what_waits_for_a_person_and_never_as_the_category(
    loaded: DbSettings,
) -> None:
    with loaded.connect(APP_ROLE) as conn:
        names = [r[0] for r in conn.execute(b"select name from category order by name limit 2")]
        # The demo leaves some rows with no category, and ids are random: the fifth needs one.
        found = conn.execute(
            b"select id from txn where superseded_by is null and category_id is not null"
            b" order by id limit 5"
        )
        ids = [row[0] for row in found.fetchall()]
        conn.execute("update txn set category_id = null where id = any(%s)", (ids[:4],))
        # One waiting, one already rejected, two that disagree, none at all, and one for a row that
        # a person has filed since.
        for number, name, status in (
            (0, names[0], "pending"),
            (1, names[0], "rejected"),
            (2, names[0], "pending"),
            (2, names[1], "pending"),
            (4, names[0], "pending"),
        ):
            conn.execute(
                "insert into category_suggestion (txn_id, job_id, category_id, source, status)"
                " select %s, gen_random_uuid(), id, 'model', %s from category where name = %s",
                (ids[number], status, name),
            )
    with loaded.connect("redoubt_ask") as conn:
        seen = {
            row[0]: row[1:]
            for row in conn.execute(
                "select id, category, suggested_category from ask.transactions where id = any(%s)",
                (ids,),
            ).fetchall()
        }
    assert all(seen[i][0] is None for i in ids[:4])
    assert [seen[i][1] for i in ids[:4]] == [names[0], None, None, None]
    assert seen[ids[4]][0] is not None and seen[ids[4]][1] is None


def test_date_helper_columns(loaded: DbSettings) -> None:
    with loaded.connect("redoubt_ask") as conn:
        bad = conn.execute(
            b"select count(*) from ask.transactions where year <> extract(year from posted_on)"
            b" or month <> to_char(posted_on, 'YYYY-MM')"
            b" or quarter <> year || '-Q' || ((extract(month from posted_on)::int + 2) / 3)"
        ).fetchone()
        q3 = conn.execute(
            b"select count(*) from ask.transactions where quarter = '2026-Q3'"
        ).fetchone()
    assert bad == (0,)
    assert q3 is not None and q3[0] > 0


def test_superseded_pending_rows_are_hidden(loaded: DbSettings) -> None:
    replaced = len(superseded_pending(ROWS))
    with loaded.connect("redoubt_ask") as conn:
        visible = conn.execute(b"select count(*) from ask.transactions").fetchone()
    assert visible == (len(ROWS) - replaced,)


def test_read_role_still_cannot_see_the_tables(loaded: DbSettings) -> None:
    with loaded.connect("redoubt_ask") as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(b"select * from public.txn")
