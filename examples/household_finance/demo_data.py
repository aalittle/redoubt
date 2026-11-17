"""`redoubt demo-data`: load the hand-made household from the model spike into the real tables.

A copy of spikes/r7b/data.py (issue #5), which is not importable, with amounts in integer cents.
Entirely fictional: Nov 2025 to Oct 2026, seeded, so every machine gets the same rows. The real
synthetic generator is `redoubt generate`; this is the small, fixed set the first slice runs on.

Rows go in through redoubt_app, like the real importer. data_origin is left at its fail-closed
default of 'real', so this data never unlocks the API route.
"""

import argparse
import random
import sys
from dataclasses import dataclass
from datetime import date

import psycopg
from psycopg.rows import TupleRow

from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings, SettingsError, load_settings

HOUSEHOLD_NAME = "Demo Household"
OWNER_NAME = "Demo Owner"

CHEQUING: tuple[str, str] = ("Everyday Chequing", "checking")
SAVINGS: tuple[str, str] = ("High Interest Savings", "savings")
VISA: tuple[str, str] = ("Travel Visa", "credit")
ACCOUNTS = (CHEQUING, SAVINGS, VISA)

CATEGORIES = (
    "Dining",
    "Gas",
    "Groceries",
    "Health",
    "Income",
    "Rent",
    "Shopping",
    "Subscriptions",
    "Transfer",
    "Travel",
    "Utilities",
)
MONTHS = [(2025, 11), (2025, 12)] + [(2026, m) for m in range(1, 11)]


class DemoDataError(Exception):
    """The database already holds a household, so loading would mix data."""


@dataclass(frozen=True)
class Row:
    posted_on: date
    amount_cents: int  # negative is money out
    status: str
    description: str
    category: str | None
    account: tuple[str, str]
    is_transfer: bool


def _cents(text: str) -> int:
    whole, _, fraction = text.lstrip("-").partition(".")
    value = int(whole) * 100 + int(fraction.ljust(2, "0"))
    return -value if text.startswith("-") else value


def _money(rng: random.Random, low: int, high: int) -> int:
    return rng.randint(low * 100, high * 100)


def build_rows() -> list[Row]:
    """The spike's rows, in the same order and from the same random sequence."""
    rng = random.Random(7)
    rows: list[Row] = []

    def add(
        when: date,
        amount: int | str,
        description: str,
        category: str | None,
        account: tuple[str, str] = VISA,
        is_transfer: bool = False,
        status: str = "posted",
    ) -> None:
        cents = _cents(amount) if isinstance(amount, str) else amount
        rows.append(Row(when, cents, status, description, category, account, is_transfer))

    for year, month in MONTHS:
        add(date(year, month, 1), "3200.00", "ACME PAYROLL", "Income", CHEQUING)
        add(date(year, month, 15), "3200.00", "ACME PAYROLL", "Income", CHEQUING)
        add(date(year, month, 1), "-1850.00", "OAKWOOD PROPERTY MGMT", "Rent", CHEQUING)
        add(date(year, month, 5), -_money(rng, 80, 140), "NS POWER", "Utilities", CHEQUING)
        add(date(year, month, 8), "-75.00", "BELL INTERNET", "Utilities", CHEQUING)
        add(date(year, month, 15), "-16.49", "NETFLIX.COM", "Subscriptions")
        add(date(year, month, 15), "-10.99", "SPOTIFY P0A1B2", "Subscriptions")

        add(date(year, month, 2), "-500.00", "TRANSFER TO SAVINGS", "Transfer", CHEQUING, True)
        add(date(year, month, 2), "500.00", "TRANSFER FROM CHEQUING", "Transfer", SAVINGS, True)
        payment = _money(rng, 900, 1800)
        add(date(year, month, 20), -payment, "VISA PAYMENT", "Transfer", CHEQUING, True)
        add(date(year, month, 20), payment, "PAYMENT THANK YOU", "Transfer", VISA, True)

        grocers = ["SOBEYS #412", "LOBLAWS 1023", "COSTCO WHSE #1550"]
        for _ in range(rng.randint(6, 9)):
            when = date(year, month, rng.randint(3, 28))
            add(when, -_money(rng, 30, 220), rng.choice(grocers), "Groceries")
        diners = ["STARBUCKS #7781", "TIM HORTONS #3301", "THE BICYCLE THIEF", "PIZZA DELIGHT"]
        for _ in range(rng.randint(5, 8)):
            when = date(year, month, rng.randint(3, 28))
            add(when, -_money(rng, 5, 95), rng.choice(diners), "Dining")
        for _ in range(rng.randint(2, 3)):
            when = date(year, month, rng.randint(3, 28))
            add(when, -_money(rng, 40, 85), rng.choice(["IRVING OIL", "ESSO 2231"]), "Gas")
        for _ in range(rng.randint(2, 4)):
            when = date(year, month, rng.randint(3, 28))
            add(when, -_money(rng, 15, 240), rng.choice(["AMAZON.CA", "CANADIAN TIRE"]), "Shopping")
        add(date(year, month, 12), -_money(rng, 10, 70), "SHOPPERS DRUG MART", "Health")

    add(date(2026, 2, 10), "-612.40", "WESTJET", "Travel")
    add(date(2026, 8, 4), "-842.17", "AIR CANADA", "Travel")
    add(date(2026, 8, 6), "-389.60", "HILTON HALIFAX", "Travel")

    add(date(2026, 1, 22), "34.99", "AMAZON.CA REFUND", "Shopping")
    add(date(2026, 3, 11), "18.25", "SOBEYS #412 REFUND", "Groceries")
    add(date(2026, 6, 9), "120.00", "CANADIAN TIRE REFUND", "Shopping")
    add(date(2026, 8, 19), "389.60", "HILTON HALIFAX REFUND", "Travel")

    add(date(2026, 4, 3), "-22.00", "SQ *UNKNOWN VENDOR", None)
    add(date(2026, 5, 17), "-48.50", "SQ *UNKNOWN VENDOR", None)
    add(date(2026, 9, 2), "-13.75", "PAYPAL *XK2291", None)

    add(date(2026, 10, 29), "-64.12", "SOBEYS #412", "Groceries", status="pending")
    add(date(2026, 10, 30), "-18.40", "STARBUCKS #7781", "Dining", status="pending")
    add(date(2026, 10, 31), "-52.00", "IRVING OIL", "Gas", status="pending")

    return rows


def _one(conn: psycopg.Connection[TupleRow], query: bytes, *params: object) -> str:
    row = conn.execute(query, params).fetchone()
    assert row is not None  # every query here is an INSERT ... RETURNING or a count
    return str(row[0])


def load(settings: DbSettings) -> int:
    """Insert the household in one transaction, as redoubt_app. Returns the number of rows."""
    rows = build_rows()
    with settings.connect(APP_ROLE) as conn, conn.transaction():
        if _one(conn, b"select count(*) from household") != "0":
            raise DemoDataError(
                "a household already exists; demo data loads only into an empty one"
            )
        household = _one(
            conn, b"insert into household (name) values (%s) returning id", HOUSEHOLD_NAME
        )
        user = _one(
            conn, b"insert into app_user (display_name) values (%s) returning id", OWNER_NAME
        )
        member = _one(
            conn,
            b"insert into membership (household_id, user_id, role)"
            b" values (%s, %s, 'owner') returning id",
            household,
            user,
        )
        accounts: dict[tuple[str, str], str] = {
            account: _one(
                conn,
                b"insert into account (household_id, name, kind) values (%s, %s, %s) returning id",
                household,
                *account,
            )
            for account in ACCOUNTS
        }
        categories = {
            name: _one(conn, b"insert into category (name) values (%s) returning id", name)
            for name in CATEGORIES
        }
        batch = _one(
            conn,
            b"insert into import_batch"
            b" (imported_by, file_sha256, profile, rows_seen, rows_added, rows_superseded)"
            b" values (%s, 'demo-data', 'demo', %s, %s, 0) returning id",
            member,
            len(rows),
            len(rows),
        )
        # Transfers are added in pairs, out then in, so consecutive transfer rows share an id.
        pair_id: str | None = None
        with conn.cursor() as cursor:
            for index, row in enumerate(rows):
                transfer: str | None = None
                if row.is_transfer:
                    if pair_id is None:
                        pair_id = _one(conn, b"select gen_random_uuid()")
                        transfer = pair_id
                    else:
                        transfer, pair_id = pair_id, None
                cursor.execute(
                    b"insert into txn (account_id, posted_on, amount_cents, status,"
                    b" raw_description, norm_description, category_id, category_source,"
                    b" transfer_pair_id, import_batch, dedupe_key)"
                    b" values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        accounts[row.account],
                        row.posted_on,
                        row.amount_cents,
                        row.status,
                        row.description,
                        row.description,
                        categories[row.category] if row.category else None,
                        "human" if row.category else None,
                        transfer,
                        batch,
                        f"demo-{index}",
                    ),
                )
    return len(rows)


def configure(parser: argparse.ArgumentParser) -> None:
    parser.description = "Load the small hand-made household into an empty database. No real data."
    parser.set_defaults(handler=run)


def run(_: argparse.Namespace) -> int:
    try:
        count = load(load_settings())
    except (DemoDataError, SettingsError, psycopg.Error) as error:
        print(f"redoubt demo-data: {error}", file=sys.stderr)
        return 1
    print(f"loaded {count} transactions into a new household")
    return 0
