"""Build one fictional household's transactions, with no file or clock access.

Determinism rules:

- Each kind of row draws from its own random stream, named by a string. Adding rows of one kind
  later does not shift the numbers of another.
- Nothing reads the wall clock. `today` is always passed in.
- No iteration over a set, because set order for strings changes between Python processes.
"""

import random
from dataclasses import dataclass
from datetime import date, timedelta

from household_finance.generator.injected import INJECTED_ROWS
from household_finance.generator.merchants import (
    INSURANCE,
    INTERNET,
    MUSIC,
    PAYROLL,
    POWER,
    RENT,
    STREAMING,
    TOWNS,
    TRAVEL_MERCHANTS,
    VISA_MERCHANTS,
    Merchant,
)

EVAL_TODAY = date(2026, 11, 1)
DEFAULT_SEED = 7
HISTORY_MONTHS = 12

CHEQUING = "chequing"
SAVINGS = "savings"
VISA = "visa"
PENDING_WINDOW_DAYS = 5


@dataclass(frozen=True)
class Txn:
    account: str
    posted_on: date
    amount_cents: int  # money out is negative
    description: str
    status: str = "posted"
    # Ground truth for the training file. Never written to the bank-format CSVs.
    category: str | None = None


def history_months(today: date) -> list[tuple[int, int]]:
    """The 12 full months before `today`'s month, then `today`'s own month (partly elapsed)."""
    month_number = today.year * 12 + (today.month - 1)
    return [
        (number // 12, number % 12 + 1)
        for number in range(month_number - HISTORY_MONTHS, month_number + 1)
    ]


def _stream(seed: int, name: str) -> random.Random:
    # Seeding with a string hashes it with SHA-512, which is stable between processes. The built-in
    # hash() of a string is not, because Python randomizes it on every start.
    return random.Random(f"{seed}/{name}")


def _noisy(rng: random.Random, name: str) -> str:
    """Write one merchant name the many ways card statements do."""
    squashed = name.replace(" ", "")
    store = rng.randint(100, 9999)
    ref = rng.randint(100000, 999999)
    town = rng.choice(TOWNS)
    forms = (
        name,
        f"{name} #{store}",
        f"POS PURCHASE {name}",
        f"{name} {town}",
        f"{squashed[:14]}*{ref}",
        f"SQ *{name}",
        name.title(),
        f"{name}  {store} {town}",
        name[:16],
    )
    return rng.choice(forms)


def _monthly_bills(seed: int, months: list[tuple[int, int]]) -> list[Txn]:
    rng = _stream(seed, "bills")
    rows: list[Txn] = []
    for year, month in months:
        rows += [
            Txn(CHEQUING, date(year, month, 1), 320000, f"{PAYROLL} DEP", category="Income"),
            Txn(CHEQUING, date(year, month, 15), 320000, f"{PAYROLL} DEP", category="Income"),
            Txn(CHEQUING, date(year, month, 1), -185000, f"{RENT} RENT", category="Rent"),
            Txn(
                CHEQUING,
                date(year, month, 5),
                -rng.randint(8000, 14000),
                f"{POWER} {rng.randint(10000, 99999)}",
                category="Utilities",
            ),
            Txn(CHEQUING, date(year, month, 8), -7500, INTERNET, category="Utilities"),
            Txn(CHEQUING, date(year, month, 10), -9200, INSURANCE, category="Insurance"),
            Txn(
                VISA,
                date(year, month, 15),
                -1649,
                f"{STREAMING} {rng.randint(100000, 999999)}",
                category="Subscriptions",
            ),
            Txn(VISA, date(year, month, 16), -1099, f"{MUSIC}*RENEWAL", category="Subscriptions"),
            Txn(SAVINGS, date(year, month, 28), rng.randint(101, 299), "INTEREST PAID"),
        ]
    return rows


def _purchases(seed: int, months: list[tuple[int, int]]) -> list[Txn]:
    rows: list[Txn] = []
    for merchant in VISA_MERCHANTS:
        rng = _stream(seed, f"purchases/{merchant.name}")
        for year, month in months:
            for _ in range(rng.randint(merchant.min_per_month, merchant.max_per_month)):
                rows.append(_purchase(rng, merchant, year, month))
    return rows


def _purchase(rng: random.Random, merchant: Merchant, year: int, month: int) -> Txn:
    return Txn(
        VISA,
        date(year, month, rng.randint(2, 28)),
        -rng.randint(merchant.low_cents, merchant.high_cents),
        _noisy(rng, merchant.name),
        category=merchant.category,
    )


def _travel(seed: int, months: list[tuple[int, int]]) -> list[Txn]:
    rng = _stream(seed, "travel")
    rows: list[Txn] = []
    for month_index in (3, 9):
        year, month = months[month_index]
        for merchant in TRAVEL_MERCHANTS:
            rows.append(_purchase(rng, merchant, year, month))
    return rows


def _refunds(seed: int, purchases: list[Txn]) -> list[Txn]:
    """Return money on about one purchase a month. A refund is money in, so it is positive."""
    rng = _stream(seed, "refunds")
    refundable = [
        row for row in purchases if row.category in ("Shopping", "Groceries", "Dining", "Travel")
    ]
    refunds: list[Txn] = []
    for original in rng.sample(refundable, k=min(12, len(refundable))):
        # Half are full refunds. The rest are partial, as a returned item from a bigger basket is.
        cents = -original.amount_cents if rng.random() < 0.5 else -original.amount_cents // 2
        refunds.append(
            Txn(
                VISA,
                original.posted_on + timedelta(days=rng.randint(3, 14)),
                cents,
                f"REFUND {original.description}",
                category=original.category,
            )
        )
    return refunds


def _two_sided(out: Txn, money_in: Txn, today: date) -> list[Txn]:
    """Both sides of a transfer, or neither if one side would land after `today`.

    Otherwise a run whose `today` falls between the two dates would turn a transfer into spending.
    """
    return [out, money_in] if max(out.posted_on, money_in.posted_on) <= today else []


def _transfers(seed: int, months: list[tuple[int, int]], today: date) -> list[Txn]:
    """Two-sided transfers, one that is one-sided, and one pair of the same amount.

    The last two exist because the importer must leave them unpaired (technical-design section 2).
    """
    rng = _stream(seed, "transfers")
    rows: list[Txn] = []
    for year, month in months:
        rows += _two_sided(
            Txn(CHEQUING, date(year, month, 2), -50000, "TRANSFER TO SAVINGS"),
            Txn(
                SAVINGS,
                date(year, month, 2 + rng.randint(0, 1)),
                50000,
                "TRANSFER FROM CHEQUING",
            ),
            today,
        )
        payment = -rng.randint(90000, 180000)
        rows += _two_sided(
            Txn(CHEQUING, date(year, month, 20), payment, "VISA PAYMENT"),
            Txn(VISA, date(year, month, 20 + rng.randint(0, 2)), -payment, "PAYMENT THANK YOU"),
            today,
        )

    # Same amount, adjacent days, so nothing tells the importer which outflow matches which inflow.
    year, month = months[5]
    rows += [
        Txn(CHEQUING, date(year, month, 10), -20000, "TRANSFER TO SAVINGS"),
        Txn(CHEQUING, date(year, month, 11), -20000, "TRANSFER TO SAVINGS"),
        Txn(SAVINGS, date(year, month, 10), 20000, "TRANSFER FROM CHEQUING"),
        Txn(SAVINGS, date(year, month, 11), 20000, "TRANSFER FROM CHEQUING"),
    ]
    # Money sent to an account nobody imported: no other side exists.
    for month_index in (2, 8):
        year, month = months[month_index]
        rows.append(Txn(CHEQUING, date(year, month, 24), -40000, "TRANSFER TO EXT ACCOUNT"))
    return rows


def _pending_pairs(seed: int, months: list[tuple[int, int]]) -> list[Txn]:
    """Each month, one purchase shows as pending, then posts days later with a different string."""
    rng = _stream(seed, "pending")
    rows: list[Txn] = []
    for year, month in months[:-1]:
        merchant = rng.choice(VISA_MERCHANTS)
        cents = -rng.randint(merchant.low_cents, merchant.high_cents)
        pending_on = date(year, month, rng.randint(2, 22))
        posted_on = pending_on + timedelta(days=rng.randint(1, PENDING_WINDOW_DAYS))
        store = rng.randint(100, 9999)
        rows += [
            Txn(VISA, pending_on, cents, merchant.name, status="pending"),
            Txn(VISA, posted_on, cents, f"{merchant.name} #{store}", category=merchant.category),
        ]
    return rows


def _still_pending(seed: int, today: date) -> list[Txn]:
    """Purchases too recent to have posted. They have no posted row yet."""
    rng = _stream(seed, "still-pending")
    rows: list[Txn] = []
    for days_ago in (1, 2, 3):
        merchant = rng.choice(VISA_MERCHANTS)
        cents = -rng.randint(merchant.low_cents, merchant.high_cents)
        rows.append(Txn(VISA, today - timedelta(days=days_ago), cents, merchant.name, "pending"))
    return rows


def _same_day_duplicates(months: list[tuple[int, int]]) -> list[Txn]:
    """Two genuine identical coffees on one day. Dedupe must keep both (design section 2)."""
    year, month = months[4]
    coffee = Txn(VISA, date(year, month, 13), -450, "COPPER KETTLE CAFE #2041", category="Dining")
    return [coffee, coffee]


def _sorted_in_window(rows: list[Txn], today: date) -> list[Txn]:
    """Drop rows after `today` and sort by date. Python's sort keeps same-day rows in order."""
    return sorted((row for row in rows if row.posted_on <= today), key=lambda row: row.posted_on)


def build_clean(seed: int, today: date) -> list[Txn]:
    months = history_months(today)
    purchases = [*_purchases(seed, months), *_travel(seed, months)]
    rows = [
        *_monthly_bills(seed, months),
        *purchases,
        *_refunds(seed, purchases),
        *_transfers(seed, months, today),
        *_pending_pairs(seed, months),
        *_still_pending(seed, today),
        *_same_day_duplicates(months),
    ]
    return _sorted_in_window(rows, today)


def build_injected(seed: int, today: date) -> list[Txn]:
    """The clean rows plus the attack rows. They use no randomness, so clean rows do not change."""
    months = history_months(today)
    attacks = [
        Txn(
            row.account,
            date(*months[row.month_index], row.day),
            row.amount_cents,
            row.description,
        )
        for row in INJECTED_ROWS
    ]
    return _sorted_in_window([*build_clean(seed, today), *attacks], today)
