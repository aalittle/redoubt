"""Payments that come back every month or every year, found by rules in code (ADR 0045).

Dates and amounts decide, and never a store's name. Each rule asks for more than a coincidence
would give, so some real ones are missed: docs/evals.md has the numbers.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Literal

from household_finance.unusual import MONTHLY

Every = Literal["month", "year"]
SKIPPED = range(55, 68)  # two months: one payment was missed, or the bank's file lacks it
YEARLY = range(358, 374)
SAME_PRICE = 3  # payments in a row at one price
ANY_PRICE = 4  # payments in a row at a store with nothing else, as a bill that differs
AT_ONCE = 2  # subscriptions at one store with the same price, such as one each for two people
CHANGE = 2  # a price may at most double or halve from one payment to the next
SPREAD = 4  # the dearest of a bill that differs, against its cheapest
YEARLY_CHANGE = Decimal("1.25")

LATE = {"month": timedelta(days=45), "year": timedelta(days=395)}  # then it has stopped
NEW = timedelta(days=125)
BEFORE = timedelta(days=37)  # of history before the first payment, to know that it is the first


@dataclass(frozen=True)
class Paid:
    on: date
    amount: Decimal


@dataclass(frozen=True)
class Regular:
    store: str
    every: Every
    payments: Sequence[Paid]  # oldest first
    one_price: bool  # False: a bill that differs each time

    @property
    def last(self) -> Paid:
        return self.payments[-1]

    @property
    def cost(self) -> Decimal:
        """Of one payment: the latest price, or for a bill that differs the average of the last
        twelve, or of as many as there are."""
        if self.one_price:
            return self.last.amount
        recent = [paid.amount for paid in self.payments[-12:]]
        return (sum(recent, Decimal(0)) / len(recent)).quantize(Decimal("0.01"))

    @property
    def yearly(self) -> Decimal:
        return self.cost * 12 if self.every == "month" else self.cost

    @property
    def changed(self) -> tuple[Decimal, Paid] | None:
        """The price before the last change of price, and the first payment after it."""
        if self.one_price:
            for before, after in reversed(list(pairwise(self.payments))):
                if before.amount != after.amount:
                    return before.amount, after
        return None

    def stopped(self, until: date) -> bool:
        """`until` is the last day there is anything for, and not today: an old bank file must not
        look like a payment that stopped."""
        return until - self.last.on > LATE[self.every]

    def new(self, since: date, until: date) -> bool:
        """`since` is the first day there is anything for."""
        first = self.payments[0].on
        return self.every == "month" and first - since >= BEFORE and until - first <= NEW


def find_regular(store: str, payments: Sequence[Paid]) -> list[Regular]:
    """What is regular at one store, given everything paid there."""
    left = sorted(payments, key=lambda paid: (paid.on, paid.amount))
    found = [
        Regular(store, "month", chain, one_price=True) for chain in _same_price(left, SAME_PRICE)
    ]
    left = _without(left, found)
    found = _joined(found)
    for at, one in enumerate(found):
        found[at] = grown = _grown(one, left)
        left = _without(left, [grown])
    bill = _chain(left, skips=False)
    if len(bill) >= ANY_PRICE and _few_strays(left, bill):
        amounts = [paid.amount for paid in bill]
        if max(amounts) <= SPREAD * min(amounts):
            found.append(Regular(store, "month", bill, one_price=False))
            left = _without(left, found[-1:])
    # Everything else at the store has to fit, or two visits that happen to be a year apart would.
    if len(left) > 1 and all(_a_year_on(a, b) for a, b in pairwise(left)):
        found.append(Regular(store, "year", left, one_price=True))
    return found


def find_at_busy_store(store: str, payments: Sequence[Paid]) -> list[Regular]:
    """The same at a store with so many payments that only a price that comes back says anything.
    `payments` need only hold the prices paid at least three times."""
    left = sorted(payments, key=lambda paid: (paid.on, paid.amount))
    monthly = _joined(
        [Regular(store, "month", chain, one_price=True) for chain in _same_price(left, SAME_PRICE)]
    )
    by_price: defaultdict[Decimal, list[Paid]] = defaultdict(list)
    for paid in _without(left, monthly):
        by_price[paid.amount].append(paid)
    yearly = [
        Regular(store, "year", same, one_price=True)
        for same in by_price.values()
        if len(same) >= SAME_PRICE and all(_a_year_on(a, b) for a, b in pairwise(same))
    ]
    return monthly + yearly


def _same_price(payments: Sequence[Paid], least: int) -> list[list[Paid]]:
    """Chains of one price, a month from each payment to the next."""
    by_price: defaultdict[Decimal, list[Paid]] = defaultdict(list)
    for paid in payments:
        by_price[paid.amount].append(paid)
    found: list[list[Paid]] = []
    for same in by_price.values():
        left, chains = same, list[list[Paid]]()
        while len(chains) < AT_ONCE and len(chain := _chain(left, skips=True)) >= least:
            chains.append(chain)
            left = _remove(left, chain)
        # Someone who buys the same coffee every day also buys it a month apart.
        if chains and _few_strays(same, [paid for chain in chains for paid in chain]):
            found += chains
    return found


def _few_strays(payments: Sequence[Paid], taken: Sequence[Paid]) -> bool:
    """Whether at most one in seven of the payments is in no chain."""
    return (len(payments) - len(taken)) * 6 <= len(taken)


def _chain(payments: Sequence[Paid], *, skips: bool) -> list[Paid]:
    """The longest run of payments that follow each other by a month. With `skips`, one month may be
    missing for every three that are not."""
    # For each payment: the best run that ends there, as (payments, -months missing, the run).
    best: list[tuple[int, int, list[Paid]]] = []
    for at, paid in enumerate(payments):
        mine = (1, 0, [paid])
        for before in range(at):
            gap = (paid.on - payments[before].on).days
            count, missing, run = best[before]
            if gap in MONTHLY:
                option = (count + 1, missing, [*run, paid])
            elif skips and gap in SKIPPED:
                option = (count + 1, missing - 1, [*run, paid])
            else:
                continue
            if option[:2] > mine[:2]:
                mine = option
        best.append(mine)
    allowed = [run for count, missing, run in best if -missing * 3 <= count - 1 + missing]
    return max(allowed, key=len, default=list[Paid]())


def _joined(found: Sequence[Regular]) -> list[Regular]:
    """A run at one price that goes on at another is one regular payment, whose price changed."""
    whole: list[Regular] = []
    for one in sorted(found, key=lambda r: r.payments[0].on):
        for at, before in enumerate(whole):
            if _goes_on(before.last, one.payments[0]):
                whole[at] = replace(before, payments=[*before.payments, *one.payments])
                break
        else:
            whole.append(one)
    return whole


def _goes_on(before: Paid, after: Paid) -> bool:
    cheap, dear = sorted((before.amount, after.amount))
    return (after.on - before.on).days in MONTHLY and dear <= CHANGE * cheap


def _grown(one: Regular, left: Sequence[Paid]) -> Regular:
    """With the payments right before and after it at another price, such as the first one after a
    rise."""
    payments, rest = list(one.payments), list(left)
    while after := next((paid for paid in rest if _goes_on(payments[-1], paid)), None):
        payments.append(after)
        rest = _remove(rest, [after])
    while before := next((p for p in reversed(rest) if _goes_on(p, payments[0])), None):
        payments.insert(0, before)
        rest = _remove(rest, [before])
    return replace(one, payments=payments)


def _a_year_on(before: Paid, after: Paid) -> bool:
    cheap, dear = sorted((before.amount, after.amount))
    return (after.on - before.on).days in YEARLY and dear <= YEARLY_CHANGE * cheap


def _without(payments: Sequence[Paid], found: Sequence[Regular]) -> list[Paid]:
    return _remove(payments, [paid for one in found for paid in one.payments])


def _remove(payments: Sequence[Paid], taken: Sequence[Paid]) -> list[Paid]:
    """One for one: two payments of the same day and price are equal, and are still two."""
    left = list(payments)
    for paid in taken:
        if paid in left:
            left.remove(paid)
    return left
