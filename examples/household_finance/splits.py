"""Splitting one purchase between categories (ADR 0060).

A part is an amount taken out of the purchase and filed under another category. The rest keeps the
purchase's own category and is never stored, so the parts always add up to what the bank says.
"""

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Annotated
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow
from pydantic import BaseModel, ConfigDict, Field, model_validator

from household_finance.generator.profiles import format_cents
from household_finance.importer import MAX_CENTS
from redoubt.approvals import ApplyContext, ApplyError, Change

Connection = psycopg.Connection[TupleRow]
SPLIT, UNSPLIT = "split_purchase", "unsplit_purchase"
MOST_PARTS = 20
_AMOUNT = re.compile(r"\$?(\d{1,3}(?:,\d{3})+|\d{1,10})(?:\.(\d{1,2}))?", re.ASCII)
IS_SPLIT = "it is split between categories; take the split back first"
# For a list of rows a person reads. A part is less than what the bank's own page shows.
SHOWN_NAME = (
    "description || CASE WHEN part_of IS NULL THEN '' ELSE ' (part of ' || part_of || ')' END"
    " AS description"
)


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Annotated[str, Field(min_length=1, max_length=40)]
    cents: int = Field(gt=0, lt=MAX_CENTS)


class SplitPurchase(BaseModel):
    """What to take out of a purchase, and where each part belongs."""

    model_config = ConfigDict(extra="forbid")
    txn: UUID
    parts: list[Part] = Field(min_length=1, max_length=MOST_PARTS)

    @model_validator(mode="after")
    def no_repeats(self) -> "SplitPurchase":
        if len({part.category for part in self.parts}) != len(self.parts):
            raise ValueError("a category is listed twice")
        return self


class UnsplitPurchase(BaseModel):
    """`parts` is what the person saw. If it has changed since, nothing is taken back."""

    model_config = ConfigDict(extra="forbid")
    txn: UUID
    parts: list[Part] = Field(min_length=1)


@dataclass(frozen=True)
class Purchase:
    id: UUID
    on: date
    description: str
    account: str
    cents: int  # what the bank says, as a positive number
    category: str | None
    parts: tuple[Part, ...]

    @property
    def rest(self) -> int:
        return self.cents - sum(part.cents for part in self.parts)


# Money out that is a purchase. A pending one is another row once it has posted, and the split would
# be lost without a word.
_CAN_BE_SPLIT = (
    "t.superseded_by is null and t.transfer_pair_id is null and t.status = 'posted'"
    " and t.amount_cents < 0 and t.in_totals and c.name is distinct from 'Income'"
)


def purchases_where(conn: Connection, where: str, *params: object, most: int) -> list[Purchase]:
    rows = conn.execute(
        "select t.id, t.posted_on, t.norm_description, a.name, -t.amount_cents, c.name"
        " from txn t join account a on a.id = t.account_id"
        f" left join category c on c.id = t.category_id where {where}"
        " order by t.posted_on desc, t.norm_description, t.id limit %s".encode(),
        (*params, most),
    ).fetchall()
    parts: dict[UUID, list[Part]] = {}
    for txn, name, cents in conn.execute(
        "select p.txn_id, c.name, -p.amount_cents from txn_part p"
        " join category c on c.id = p.category_id where p.txn_id = any(%s) order by p.id",
        ([row[0] for row in rows],),
    ).fetchall():
        parts.setdefault(txn, []).append(Part(category=name, cents=cents))
    return [
        Purchase(id, on, name, account, cents, category, tuple(parts.get(id, ())))
        for id, on, name, account, cents, category in rows
    ]


def can_be_split(conn: Connection, text: str = "", most: int = 100) -> list[Purchase]:
    """The newest purchases, or the newest with these words in the name."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    where = f"{_CAN_BE_SPLIT} and t.norm_description ilike %s"
    return purchases_where(conn, where, f"%{escaped}%", most=most)


def split_now(conn: Connection) -> list[Purchase]:
    return purchases_where(
        conn, "t.id in (select txn_id from txn_part) and t.superseded_by is null", most=1000
    )


def find_purchase(conn: Connection, txn: UUID) -> Purchase | None:
    return next(iter(purchases_where(conn, "t.id = %s", txn, most=1)), None)


def labels(purchases: Sequence[Purchase]) -> dict[str, Purchase]:
    """What to call each in a list to choose from. Two that look the same get a number, and it
    doesn't matter which of them is split."""
    seen: Counter[str] = Counter()
    found: dict[str, Purchase] = {}
    for one in purchases:
        label = f"{one.on.isoformat()}  {one.description}  {format_cents(one.cents)}  {one.account}"
        seen[label] += 1
        found[label if seen[label] == 1 else f"{label} ({seen[label]})"] = one
    return found


def why_not_split(conn: Connection, payload: SplitPurchase) -> str | None:
    """Why this can't be done, or None if it can. The caller holds the row, if it will write."""
    found = purchases_where(conn, f"{_CAN_BE_SPLIT} and t.id = %s", payload.txn, most=1)
    if not found:
        return (
            "only a purchase that has posted can be split, and not one that is left out of totals,"
            " or that moves money between your own accounts"
        )
    (purchase,) = found
    known = {row[0] for row in conn.execute("select name from category").fetchall()}
    for part in payload.parts:
        if part.category not in known:
            return f"there is no category named {part.category!r}"
        if part.category == "Income":
            return "money you spent can't be income"
        if part.category == purchase.category:
            return f"it is under {part.category} already, and so is what is left of it"
        if part.category in {one.category for one in purchase.parts}:
            return f"a part of it is under {part.category} already; take the split back first"
    taken = sum(part.cents for part in payload.parts)
    if taken >= purchase.rest:
        return (
            f"the parts come to {format_cents(taken)}, and must come to less than"
            f" {format_cents(purchase.rest)}, so that something stays where it is"
        )
    return None


def _hold(conn: Connection, txn: UUID) -> None:
    conn.execute("select 1 from txn where id = %s for no key update", (txn,))


def apply_split(
    conn: Connection, context: ApplyContext, payload: SplitPurchase
) -> Sequence[Change]:
    _hold(conn, payload.txn)
    if (why := why_not_split(conn, payload)) is not None:
        raise ApplyError(why)
    changes: list[Change] = []
    for part in payload.parts:
        row = conn.execute(
            "insert into txn_part (txn_id, category_id, amount_cents, proposal_id)"
            " select %s, id, %s, %s from category where name = %s returning id",
            (payload.txn, -part.cents, context.proposal_id, part.category),
        ).fetchone()
        assert row is not None
        after = {"txn": str(payload.txn), "category": part.category, "cents": -part.cents}
        changes.append(Change("txn_part", str(row[0]), None, after))
    return changes


def apply_unsplit(
    conn: Connection, context: ApplyContext, payload: UnsplitPurchase
) -> Sequence[Change]:
    _hold(conn, payload.txn)
    purchase = find_purchase(conn, payload.txn)
    if purchase is None or list(purchase.parts) != payload.parts:
        raise ApplyError("the split has changed since; look at it again")
    rows = conn.execute(
        "delete from txn_part p using category c where c.id = p.category_id and p.txn_id = %s"
        " returning p.id, c.name, p.amount_cents",
        (payload.txn,),
    ).fetchall()
    return [
        Change(
            "txn_part",
            str(number),
            {"txn": str(payload.txn), "category": name, "cents": cents},
            None,
        )
        for number, name, cents in sorted(rows)
    ]


def _left_out(conn: Connection) -> set[str]:
    return {r[0] for r in conn.execute("select name from category where not in_totals").fetchall()}


def _about(purchase: Purchase) -> list[tuple[str, str]]:
    return [
        ("Purchase", f"{purchase.description}, {format_cents(purchase.cents)}"),
        ("When and where", f"{purchase.on.isoformat()}, {purchase.account}"),
    ]


def _total_moves(cents: int) -> str:
    if not cents:
        return "stays the same"
    return f"goes {'up' if cents > 0 else 'down'} by {format_cents(abs(cents))}"


def describe_split(conn: Connection, payload: SplitPurchase) -> list[tuple[str, str]]:
    purchase = find_purchase(conn, payload.txn)
    if purchase is None:
        return [("Effect", "none: there is no such purchase")]
    if (why := why_not_split(conn, payload)) is not None:
        return [*_about(purchase), ("Can't be approved", why)]
    out = _left_out(conn)
    rest = purchase.rest - sum(part.cents for part in payload.parts)
    counted = purchase.category not in out
    # A part counts, or not, as its own category does.
    moves = sum(part.cents * ((part.category not in out) - counted) for part in payload.parts)
    return [
        *_about(purchase),
        *((part.category, format_cents(part.cents)) for part in payload.parts),
        *((f"{one.category}, as now", format_cents(one.cents)) for one in purchase.parts),
        (f"{purchase.category or 'No category yet'}, what is left", format_cents(rest)),
        (f"Spending in {purchase.on:%B %Y}", _total_moves(moves)),
    ]


def describe_unsplit(conn: Connection, payload: UnsplitPurchase) -> list[tuple[str, str]]:
    purchase = find_purchase(conn, payload.txn)
    if purchase is None or list(purchase.parts) != payload.parts:
        return [("Effect", "none: the split has changed since")]
    out = _left_out(conn)
    counted = purchase.category not in out
    moves = sum(part.cents * (counted - (part.category not in out)) for part in payload.parts)
    return [
        *_about(purchase),
        *((f"No longer under {one.category}", format_cents(one.cents)) for one in purchase.parts),
        (f"All of it under {purchase.category or 'no category yet'}", format_cents(purchase.cents)),
        (f"Spending in {purchase.on:%B %Y}", _total_moves(moves)),
    ]


def to_cents(text: str) -> int:
    """`1,234.50` or `$12` -> cents. ValueError has words for the person."""
    match = _AMOUNT.fullmatch(text.strip())
    cents = 0
    if match is not None:
        whole, frac = match[1].replace(",", ""), match[2] or ""
        cents = int(whole) * 100 + int(frac.ljust(2, "0") or 0)
    if not 0 < cents < MAX_CENTS:
        raise ValueError(f"{text.strip()!r} is not an amount such as 24.50")
    return cents


def draft_split(txn: UUID, amounts: Mapping[str, int]) -> dict[str, object]:
    parts = [Part(category=name, cents=cents) for name, cents in amounts.items()]
    return SplitPurchase(txn=txn, parts=parts).model_dump(mode="json")


def draft_unsplit(purchase: Purchase) -> dict[str, object]:
    return UnsplitPurchase(txn=purchase.id, parts=list(purchase.parts)).model_dump(mode="json")
