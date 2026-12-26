"""Money in that only a person can name: pay, a payment to a card, or money back from a store.

An import marks the deposits to ask about (`mark`). The view counts none of them until a person has
answered, so a total can be too high by a refund and never negative because of pay. The answer is a
proposal like any other. See ADR 0049.
"""

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow
from pydantic import BaseModel, ConfigDict, Field

from household_finance.store_matches import stores_now
from household_finance.stores import store_name

Connection = psycopg.Connection[TupleRow]
Kind = Literal["pay", "card_payment"]
Answer = Literal["yes", "refund", "unsure"]
PAY: Kind = "pay"
CARD_PAYMENT: Kind = "card_payment"

# Whole words. They only decide what is asked, and never what a row is.
PAY_WORDS = re.compile(
    r"\b(PAYROLL|SALARY|WAGES|PAYCHE(QUE|CK)|SALAIRE|PAIE|DIR(ECT)? DEP(OSIT)?)\b", re.IGNORECASE
)
CARD_WORDS = re.compile(
    r"\b(PAYMENTS?|PYMT|PMT|AUTOPAY|PAIEMENT|TRANSFER|XFER|TFR)\b", re.IGNORECASE
)
PAY_FROM_CENTS = 100_00  # a smaller deposit that repeats is more like interest
APART_DAYS = 5  # two deposits closer than this are not yet a habit


@dataclass(frozen=True)
class MoneyRow:
    """One shown row, in or out, that is not a move between the household's own accounts."""

    id: str
    store: str
    description: str
    account_kind: str
    posted_on: date
    cents: int  # money out is negative
    category: str | None = None
    out_of_spending: bool = False  # its category is income, or is left out of totals
    asked: Kind | None = None
    answer: Answer | None = None


def _side(row: MoneyRow) -> Kind | None:
    """What could be asked about money into this account. Money into savings counts nowhere."""
    if row.account_kind == "savings":
        return None
    return CARD_PAYMENT if row.account_kind == "credit" else PAY


def _asked_about(kind: Kind, rows: Sequence[MoneyRow], charged: bool) -> bool:
    """Whether to ask about these deposits of one name. `charged`: the same name has taken money,
    so it is a store, and money from it is most likely a refund."""
    words = CARD_WORDS if kind == CARD_PAYMENT else PAY_WORDS
    if any(words.search(row.description) for row in rows):
        return True
    if charged:
        return False
    if kind == CARD_PAYMENT:
        return True  # nothing was ever bought there, so what would it pay back?
    days = [row.posted_on for row in rows if row.cents >= PAY_FROM_CENTS]
    return bool(days) and (max(days) - min(days)).days >= APART_DAYS


def _answered(rows: Iterable[MoneyRow]) -> Answer | None:
    """What a person has already said about this name, from its newest row that says something."""
    for row in sorted(rows, key=lambda row: (row.posted_on, row.id), reverse=True):
        if row.category is not None:
            return "yes" if row.out_of_spending else "refund"
        if row.answer is not None:
            return row.answer
    return None


def to_ask(rows: Sequence[MoneyRow]) -> dict[str, tuple[Kind, Answer | None]]:
    """Each row to mark now: what to ask, and the answer if this name already has one."""
    charged = {(row.store, _side(row)) for row in rows if row.cents < 0}
    groups: defaultdict[tuple[str, Kind], list[MoneyRow]] = defaultdict(list)
    for row in rows:
        kind = _side(row)
        if row.cents > 0 and kind is not None:
            groups[(row.store, kind)].append(row)
    found: dict[str, tuple[Kind, Answer | None]] = {}
    for (store, kind), group in groups.items():
        fresh = [row for row in group if row.asked is None and row.category is None]
        if not fresh:
            continue
        known = any(row.asked is not None for row in group)
        if known or _asked_about(kind, group, (store, kind) in charged):
            answer = _answered(group)
            found |= {row.id: (kind, answer) for row in fresh}
    return found


def mark(conn: Connection) -> list[tuple[str, str, str]]:
    """Mark what to ask about, after an import has paired what it can. Returns each change as the
    importer logs it: row, column, value."""
    stores = {
        written: store
        for store, group in stores_now(conn).spellings.items()
        for written in map(store_name, group)
    }
    rows = [
        MoneyRow(str(row[0]), stores.get(store_name(row[1]), store_name(row[1])), row[1], *row[2:])
        for row in conn.execute(
            "select t.id, t.norm_description, a.kind, t.posted_on, t.amount_cents, c.name,"
            " coalesce(c.name = 'Income' or not c.in_totals, false), t.money_in, t.money_in_answer"
            " from txn t join account a on a.id = t.account_id"
            " left join category c on c.id = t.category_id"
            " where t.superseded_by is null and t.transfer_pair_id is null"
        ).fetchall()
    ]
    changes: list[tuple[str, str, str]] = []
    for row_id, (kind, answer) in sorted(to_ask(rows).items()):
        conn.execute(
            "update txn set money_in = %s, money_in_answer = %s where id = %s",
            (kind, answer, row_id),
        )
        changes.append((row_id, "money_in", kind))
        if answer is not None:
            changes.append((row_id, "money_in_answer", answer))
    return changes


@dataclass(frozen=True)
class OpenMoney:
    """What a person's answer about one name would cover, as it is now."""

    transactions: tuple[UUID, ...]
    cents: int


def open_money(conn: Connection, store: str, kind: str) -> OpenMoney:
    """The rows of this name that still have no answer, or only "I'm not sure"."""
    written = {store_name(one) for one in stores_now(conn).spellings.get(store, ())}
    rows = [
        (row[0], int(row[2]))
        for row in conn.execute(
            "select id, norm_description, amount_cents from txn where money_in = %s"
            " and category_id is null and superseded_by is null and transfer_pair_id is null"
            " and coalesce(money_in_answer, 'unsure') = 'unsure' order by id",
            (kind,),
        ).fetchall()
        if store_name(row[1]) in written
    ]
    return OpenMoney(tuple(row[0] for row in rows), sum(cents for _, cents in rows))


class SayMoneyIn(BaseModel):
    """What a person said about some deposits."""

    model_config = ConfigDict(extra="forbid")
    kind: Kind
    answer: Answer
    transactions: Annotated[list[UUID], Field(min_length=1, max_length=2000)]


SAY_MONEY_IN = "say_money_in"
QUESTIONS: Mapping[str, str] = {
    PAY: "Is this your pay?",
    CARD_PAYMENT: "Is this a payment to your card?",
}
