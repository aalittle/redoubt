"""Spike (issue #5): a small fictional household in the final ask.transactions shape.

Deterministic and entirely made up. The real synthetic generator is issue #12.
"""

import random
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

CHEQUING = ("Everyday Chequing", "checking")
SAVINGS = ("High Interest Savings", "savings")
VISA = ("Travel Visa", "credit")

CATEGORIES = [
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
]
MONTHS = [(2025, 11), (2025, 12)] + [(2026, m) for m in range(1, 11)]


@dataclass(frozen=True)
class Row:
    posted_on: date
    amount: Decimal
    status: str
    description: str
    category: str | None
    account: str
    account_kind: str
    is_transfer: bool


def _money(rng: random.Random, low: int, high: int) -> Decimal:
    return Decimal(rng.randint(low * 100, high * 100)) / 100


def build_rows() -> list[Row]:
    rng = random.Random(7)
    rows: list[Row] = []

    def add(
        when: date,
        amount: Decimal | str,
        description: str,
        category: str | None,
        account: tuple[str, str] = VISA,
        is_transfer: bool = False,
        status: str = "posted",
    ) -> None:
        rows.append(
            Row(when, Decimal(amount), status, description, category, *account, is_transfer)
        )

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
