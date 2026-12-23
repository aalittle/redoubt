"""`redoubt demo-load`: put the generator's fictional household into the database.

A stand-in until CSV import exists (#13). It inserts the generator's rows directly, with the
answers an importer would work out (transfer pairs, pending rows replaced by posted ones) taken
from what the generator built. It never touches real data: it refuses to run if any household
exists, and the one it creates is `synthetic` from its first moment.
"""

import argparse
import hashlib
import sys
import uuid
from collections.abc import Sequence
from datetime import timedelta

import psycopg
from psycopg.rows import TupleRow

from household_finance.generator.household import (
    CHEQUING,
    DEFAULT_SEED,
    EVAL_TODAY,
    PENDING_WINDOW_DAYS,
    SAVINGS,
    VISA,
    Txn,
    build_clean,
)
from redoubt.ask import trace_dir
from redoubt.db.command import command_connection
from redoubt.db.settings import SettingsError

HOUSEHOLD_NAME = "Demo household (synthetic)"
MEMBER_NAME = "demo"
PROFILE = "demo-load"
ACCOUNTS = {
    CHEQUING: ("Everyday Chequing", "checking"),
    SAVINGS: ("High Interest Savings", "savings"),
    VISA: ("Travel Visa", "credit"),
}
# Each outgoing transfer description, and the description of its other side.
TRANSFER_SIDES = {
    "TRANSFER TO SAVINGS": "TRANSFER FROM CHEQUING",
    "VISA PAYMENT": "PAYMENT THANK YOU",
}
PAIR_WINDOW_DAYS = 3


class DemoLoadError(Exception):
    """The database is not in a state the demo may be loaded into."""


def pair_transfers(rows: Sequence[Txn]) -> dict[int, uuid.UUID]:
    """Row index -> pair id, for each transfer whose other side is in the data.

    Greedy, in date order: each outgoing row takes the first unused incoming row with the
    matching description and the opposite amount, within three days. The generator's
    deliberately ambiguous pair gets paired too; the real importer must leave it (#13).
    """
    pairs: dict[int, uuid.UUID] = {}
    for out_index, out in enumerate(rows):
        other_side = TRANSFER_SIDES.get(out.description)
        if other_side is None:
            continue
        for in_index, money_in in enumerate(rows):
            if (
                in_index not in pairs
                and money_in.description == other_side
                and money_in.amount_cents == -out.amount_cents
                and timedelta(0) <= money_in.posted_on - out.posted_on
                and money_in.posted_on - out.posted_on <= timedelta(days=PAIR_WINDOW_DAYS)
            ):
                pair_id = uuid.uuid4()
                pairs[out_index] = pairs[in_index] = pair_id
                break
    return pairs


def superseded_pending(rows: Sequence[Txn]) -> dict[int, int]:
    """Pending row index -> index of the posted row that replaces it.

    The posted version has the same account and amount, lands within the pending window, and its
    description starts with the pending one (banks add a store number when it posts).
    """
    replaced: dict[int, int] = {}
    used: set[int] = set()
    for pending_index, pending in enumerate(rows):
        if pending.status != "pending":
            continue
        for posted_index, posted in enumerate(rows):
            if (
                posted_index not in used
                and posted.status == "posted"
                and posted.account == pending.account
                and posted.amount_cents == pending.amount_cents
                and posted.description.startswith(pending.description)
                and timedelta(0)
                < posted.posted_on - pending.posted_on
                <= timedelta(days=PENDING_WINDOW_DAYS)
            ):
                replaced[pending_index] = posted_index
                used.add(posted_index)
                break
    return replaced


def load_demo(conn: psycopg.Connection[TupleRow], rows: Sequence[Txn]) -> int:
    """Insert the household, one owner, three accounts, and `rows`, in one transaction.

    Returns the number of transactions inserted. Raises DemoLoadError, changing nothing, if a
    household already exists.
    """
    with conn.transaction():
        # The one_household index allows a single row, but a clear message beats a constraint
        # error. Lock first, so two loads at once can't both see an empty table.
        conn.execute(b"lock table household in exclusive mode")
        if conn.execute(b"select 1 from household").fetchone() is not None:
            raise DemoLoadError(
                "a household already exists; demo-load only runs on an empty database"
            )
        household = _one(
            conn,
            b"insert into household (name, data_origin) values (%s, 'synthetic') returning id",
            HOUSEHOLD_NAME,
        )
        user = _one(
            conn, b"insert into app_user (display_name) values (%s) returning id", MEMBER_NAME
        )
        member = _one(
            conn,
            b"insert into membership (household_id, user_id, role)"
            b" values (%s, %s, 'owner') returning id",
            household,
            user,
        )
        accounts = {
            key: _one(
                conn,
                b"insert into account (household_id, name, kind) values (%s, %s, %s) returning id",
                household,
                name,
                kind,
            )
            for key, (name, kind) in ACCOUNTS.items()
        }
        categories: dict[str, int] = {}
        for name in sorted({row.category for row in rows if row.category is not None}):
            categories[name] = int(
                _one(conn, b"insert into category (name) values (%s) returning id", name)
            )

        pairs = pair_transfers(rows)
        replaced = superseded_pending(rows)
        batch = _one(
            conn,
            b"insert into import_batch"
            b" (imported_by, file_sha256, profile, rows_seen, rows_added, rows_superseded)"
            b" values (%s, %s, %s, %s, %s, %s) returning id",
            member,
            hashlib.sha256(repr(rows).encode()).hexdigest(),
            PROFILE,
            len(rows),
            len(rows),
            len(replaced),
        )

        ids = [uuid.uuid4() for _ in rows]
        # Posted rows first, so a pending row's superseded_by points at a row that exists.
        order = sorted(range(len(rows)), key=lambda index: index in replaced)
        for index in order:
            row = rows[index]
            conn.execute(
                b"insert into txn (id, account_id, posted_on, amount_cents, status,"
                b" raw_description, norm_description, category_id, category_source,"
                b" transfer_pair_id, import_batch, dedupe_key, superseded_by)"
                b" values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    ids[index],
                    accounts[row.account],
                    row.posted_on,
                    row.amount_cents,
                    row.status,
                    row.description,
                    row.description,
                    categories.get(row.category) if row.category else None,
                    "rule" if row.category else None,
                    pairs.get(index),
                    batch,
                    f"demo:{index}",  # every row is distinct, identical coffees included
                    ids[replaced[index]] if index in replaced else None,
                ),
            )
    return len(rows)


def _one(conn: psycopg.Connection[TupleRow], query: bytes, *params: object) -> str:
    row = conn.execute(query, params).fetchone()
    if row is None:
        raise DemoLoadError("an insert returned no row")
    return str(row[0])


def configure(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Load the generator's fictional household into an empty database, marked synthetic."
    )
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    rows = build_clean(DEFAULT_SEED, EVAL_TODAY)
    try:
        with command_connection("demo-load", trace_dir(), autocommit=False) as conn:
            count = load_demo(conn, rows)
    except (DemoLoadError, SettingsError, psycopg.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"loaded {count} synthetic transactions ending {EVAL_TODAY.isoformat()}")
    return 0
