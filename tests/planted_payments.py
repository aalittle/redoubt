"""Made-up households with regular payments planted among ordinary shopping, to measure how often
`regular.py` is right. The numbers are in docs/evals.md. Fixed before the first run."""

import calendar
import random
from collections import defaultdict
from collections.abc import Mapping
from datetime import date, timedelta
from decimal import Decimal

from household_finance.regular import Paid, Regular, find_at_busy_store, find_regular

TODAY = date(2026, 12, 24)
START = date(2023, 12, 1)
DAYS = (TODAY - START).days
BUSY = 80
Household = Mapping[str, list[Paid]]


def _money(value: float) -> Decimal:
    return Decimal(str(round(value, 2)))


def _monthly(rng: random.Random, months: int, day: int) -> list[date]:
    """Charged on one day of the month, or up to three days later when that is a weekend."""
    found: list[date] = []
    for back in range(months, -1, -1):
        number = TODAY.year * 12 + TODAY.month - 1 - back
        year, month = number // 12, number % 12 + 1
        due = date(year, month, min(day, calendar.monthrange(year, month)[1]))
        if due.weekday() > 4:
            due += timedelta(days=rng.randint(0, 3))
        if START <= due <= TODAY:
            found.append(due)
    return found


def shopping(rng: random.Random) -> dict[str, list[Paid]]:
    """Ordinary shops, none of them regular: some every few days, most a few times a year."""
    stores: dict[str, list[Paid]] = {}
    for n in range(70):
        visits = rng.choice([1, 2, 2, 3, 4, 6, 9, 14, 25, 40, 70, 150, 300])
        middle = rng.choice([6, 15, 40, 90, 250])
        usual = [_money(rng.uniform(0.5, 1.6) * middle) for _ in range(4)]
        stores[f"shop {n}"] = [
            Paid(
                START + timedelta(days=rng.randrange(DAYS + 1)),
                rng.choice(usual)
                if rng.random() < 0.3
                else _money(rng.lognormvariate(0, 0.5) * middle),
            )
            for _ in range(visits)
        ]
    return stores


def planted(rng: random.Random) -> dict[str, tuple[str, list[Paid]]]:
    """What is regular: name -> (what kind it is, its payments)."""
    found: dict[str, tuple[str, list[Paid]]] = {}

    def one_price(name: str, months: int) -> list[Paid]:
        price = _money(rng.uniform(5, 180))
        return [Paid(on, price) for on in _monthly(rng, months, rng.randint(1, 31))]

    for n in range(3):
        found[f"steady {n}"] = ("one price", one_price("steady", 36))
    recent = one_price("recent", rng.randint(3, 5))
    found["recent"] = ("one price", recent)
    risen = one_price("risen", 30)
    at = rng.randrange(1, len(risen))
    risen = [
        Paid(p.on, p.amount if k < at else _money(float(p.amount) * 1.12))
        for k, p in enumerate(risen)
    ]
    found["risen"] = ("price changed once", risen)
    missed = one_price("missed", 24)
    del missed[rng.randrange(3, len(missed) - 3)]
    found["missed"] = ("one payment missing", missed)
    level = rng.uniform(40, 160)
    power = [
        Paid(
            on,
            _money(level * (1.4 if on.month in (12, 1, 2, 3) else 0.9) * rng.uniform(0.85, 1.15)),
        )
        for on in _monthly(rng, 36, rng.randint(1, 28))
    ]
    found["power"] = ("bill that differs", power)
    price, first = _money(rng.uniform(30, 900)), START + timedelta(days=rng.randrange(0, 360))
    found["yearly"] = (
        "once a year",
        [
            Paid(day, _money(float(price) * 1.05**k))
            for k in range(4)
            if (day := first + timedelta(days=365 * k + rng.randint(-2, 2))) <= TODAY
            and day >= START
        ],
    )
    return found


def seen(household: Household) -> dict[str, list[Regular]]:
    """What the screen would find: at a busy store it only gets the prices that come back."""
    found: dict[str, list[Regular]] = {}
    for store, payments in household.items():
        if len(payments) <= BUSY:
            found[store] = find_regular(store, payments)
        else:
            by_price: defaultdict[Decimal, list[Paid]] = defaultdict(list)
            for paid in payments:
                by_price[paid.amount].append(paid)
            often = [paid for same in by_price.values() if len(same) >= 3 for paid in same]
            found[store] = find_at_busy_store(store, often)
    return found
