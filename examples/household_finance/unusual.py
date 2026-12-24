"""Charges worth a second look: one that was made twice, and a regular one that went up.

Two rules in code, and no model. Each says exactly why it flagged something, so a person can check
it in a moment. A flag is a question and never a finding: nothing here changes a total. ADR 0033.
"""

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Literal

from household_finance.stores import store_name

Flagged = Literal["double charge", "price rise"]
DOUBLE: Flagged = "double charge"
RISE: Flagged = "price rise"

CLOSE = timedelta(days=3)  # two charges this near each other may be one charge made twice
SAME_BEFORE = 3  # charges in a row at one price, before a higher one is a rise
# From one monthly charge to the next. A due date on a weekend moves it by a few days.
MONTHLY = range(25, 37)


@dataclass(frozen=True)
class Charge:
    on: date
    store: str
    account: str
    amount: Decimal  # money back is negative
    pending: bool = False


@dataclass(frozen=True)
class Expected:
    """What a person said not to flag: these amounts, at this store, for this reason."""

    flag: str
    store: str
    low: Decimal
    high: Decimal


@dataclass(frozen=True)
class Flag:
    kind: Flagged
    store: str
    charges: Sequence[Charge]  # the ones it is about, oldest first
    before: Decimal | None = None  # the price until then, for a rise

    @property
    def amount(self) -> Decimal:
        return self.charges[-1].amount


def store_of(stores: Mapping[str, Sequence[str]]) -> Callable[[str], str]:
    """Any way of writing a store -> its one name, by the groups from stores.py."""
    names = {store_name(written): store for store, group in stores.items() for written in group}
    return lambda written: names.get(store_name(written), store_name(written))


def double_charges(charges: Sequence[Charge], since: date) -> list[Flag]:
    """The same amount, at the same store, on the same account, within 3 days.

    Not when it was refunded. And not when it already happened there before `since`: someone who
    often buys two of the same coffee is not being charged twice.
    """
    groups: defaultdict[tuple[str, str, Decimal], list[Charge]] = defaultdict(list)
    for charge in sorted(charges, key=lambda charge: charge.on):
        groups[charge.store, charge.account, abs(charge.amount)].append(charge)
    found: list[Flag] = []
    for (store, _, _), group in groups.items():
        runs = _runs([charge for charge in group if charge.amount > 0])
        if any(run[-1].on < since for run in runs):
            continue
        for run in runs:
            back = sum(1 for charge in group if charge.amount < 0 and charge.on >= run[0].on)
            if len(run) - back > 1:
                found.append(Flag(DOUBLE, store, run))
    return found


def _runs(charges: Sequence[Charge]) -> list[list[Charge]]:
    """Charges that follow each other within 3 days, where there is more than one."""
    runs: list[list[Charge]] = []
    for charge in charges:
        if runs and charge.on - runs[-1][-1].on <= CLOSE:
            runs[-1].append(charge)
        else:
            runs.append([charge])
    return [run for run in runs if len(run) > 1]


def price_rises(charges: Sequence[Charge], since: date) -> list[Flag]:
    """A store that charges once a month, three times the same, and then more.

    A bill that differs each month is never one of these, and neither is a store with other charges
    in between. Those are missed, so that what is flagged is nearly always right.
    """
    groups: defaultdict[str, list[Charge]] = defaultdict(list)
    for charge in sorted(charges, key=lambda charge: charge.on):
        if charge.amount > 0:
            groups[charge.store].append(charge)
    found: list[Flag] = []
    for store, group in groups.items():
        for at in range(len(group) - 1, SAME_BEFORE - 1, -1):
            if group[at].on < since:
                break
            past, new = group[at - SAME_BEFORE : at], group[at]
            monthly = all((b.on - a.on).days in MONTHLY for a, b in pairwise([*past, new]))
            was = past[-1].amount
            if monthly and new.amount > was and all(charge.amount == was for charge in past):
                if group[-1].amount >= new.amount:  # it has not come down again since
                    found.append(Flag(RISE, store, [new], before=was))
                break
    return found


def unexpected(
    flags: Sequence[Flag], expected: Sequence[Expected], name: Callable[[str], str]
) -> list[Flag]:
    """The flags nobody has settled, newest first. `name` finds the store as it is called now: an
    import since may have joined it to another."""

    def settled(flag: Flag) -> bool:
        return any(
            one.flag == flag.kind and one.low <= flag.amount <= one.high
            for one in expected
            if name(one.store) == flag.store
        )

    left = [flag for flag in flags if not settled(flag)]
    return sorted(left, key=lambda flag: (-flag.charges[-1].on.toordinal(), flag.store, flag.kind))
