"""What a regular payment is for, such as video or insurance (ADR 0046).

A person approves each one, and it changes no transaction and no total. It is only there to show
which payments are for the same thing.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, get_args

import psycopg
from psycopg.rows import TupleRow
from pydantic import BaseModel, ConfigDict, Field, model_validator

from household_finance.store_matches import find_store, stores_now
from household_finance.unusual import store_of
from redoubt.approvals import ApplyContext, ApplyError, Change

Connection = psycopg.Connection[TupleRow]
SET_KIND = "set_payment_kind"
# Narrow enough that two payments of one kind are worth knowing about. The model picks from these
# and can't add to them, as with categories (ADR 0026).
Kind = Literal[
    "Video",
    "Music",
    "News and reading",
    "Games",
    "Cloud storage",
    "Software",
    "Shopping membership",
    "Food delivery",
    "Gym and fitness",
    "Mobile phone",
    "Internet",
    "Power, heat and water",
    "Rent or mortgage",
    "Home insurance",
    "Car insurance",
    "Other insurance",
    "Loan",
    "Home security",
    "Dating",
    "Education",
    "Donation",
]
PAYMENT_KINDS: tuple[str, ...] = get_args(Kind)
NO_KIND = "Nothing"  # in a list to choose from: takes the kind away


class SetPaymentKind(BaseModel):
    """`was` is what the person saw. If it has changed since, nothing is written."""

    model_config = ConfigDict(extra="forbid")
    store: Annotated[str, Field(min_length=1, max_length=400)]
    was: Kind | None
    kind: Kind | None  # None takes it away

    @model_validator(mode="after")
    def a_change(self) -> "SetPaymentKind":
        if self.kind == self.was:
            raise ValueError("that changes nothing")
        return self


@dataclass(frozen=True)
class StoredKind:
    id: int
    store: str  # as it is called now: a match since may have given it another name
    kind: str
    created: datetime


def stored_kinds(conn: Connection) -> list[StoredKind]:
    """What is in use, newest first. Two names with a kind each may have become one store since:
    then the newest counts."""
    name = store_of(stores_now(conn).spellings)
    rows = conn.execute(
        "select id, store, kind, created_at from payment_kind where removed_at is null"
        " order by id desc"
    ).fetchall()
    return [StoredKind(row[0], name(row[1]), row[2], row[3]) for row in rows]


def kind_of(kinds: Sequence[StoredKind], store: str) -> str | None:
    return next((one.kind for one in kinds if one.store == store), None)


def rows_changed(conn: Connection, store: str, kind: str | None) -> int:
    """How many rows approving this will write: each one it takes the place of, and a new one."""
    return sum(1 for one in stored_kinds(conn) if one.store == store) + (kind is not None)


def draft_kind(conn: Connection, store: str, kind: str | None) -> tuple[dict[str, Any], int]:
    """The payload for one change, and how many rows it writes. Raises ValueError with a message
    for the person."""
    found = find_store(stores_now(conn), store)
    was = kind_of(stored_kinds(conn), found)
    if kind is not None:
        names = {name.casefold(): name for name in PAYMENT_KINDS}
        if kind.casefold() not in names:
            raise ValueError(f"there is no kind {kind!r}; there are: {'; '.join(PAYMENT_KINDS)}")
        kind = names[kind.casefold()]
    if kind == was:
        name = found.upper()
        raise ValueError(f"{name} has no kind" if kind is None else f"{name} is {kind} already")
    return {"store": found, "was": was, "kind": kind}, rows_changed(conn, found, kind)


def apply_set_payment_kind(
    conn: Connection, context: ApplyContext, payload: SetPaymentKind
) -> Sequence[Change]:
    conn.execute("lock table payment_kind in share row exclusive mode")
    kinds = stored_kinds(conn)
    if kind_of(kinds, payload.store) != payload.was:
        raise ApplyError("what this payment is for has been changed since")
    changes: list[Change] = []
    for old in kinds:
        if old.store == payload.store:
            conn.execute("update payment_kind set removed_at = now() where id = %s", (old.id,))
            before = {"store": old.store, "kind": old.kind}
            changes.append(Change("payment_kind", str(old.id), before, {"removed": True}))
    if payload.kind is not None:
        new = conn.execute(
            "insert into payment_kind (store, kind, proposal_id) values (%s, %s, %s) returning id",
            (payload.store, payload.kind, context.proposal_id),
        ).fetchone()
        assert new is not None
        after = {"store": payload.store, "kind": payload.kind}
        changes.append(Change("payment_kind", str(new[0]), None, after))
    return changes


def describe_set_payment_kind(conn: Connection, payload: SetPaymentKind) -> list[tuple[str, str]]:
    kinds = stored_kinds(conn)
    now = kind_of(kinds, payload.store)
    if now != payload.was:
        return [("Effect", "none: what this payment is for has been changed since")]
    if payload.kind is None:
        effect = f"no longer listed as {now}"
    elif now is None:
        effect = f"listed as {payload.kind}"
    else:
        effect = f"listed as {payload.kind}, and not as {now}"
    same = sorted(
        {
            one.store.upper()
            for one in kinds
            if one.kind == payload.kind and one.store != payload.store
        }
    )
    lines = [("Payment", payload.store.upper()), ("Effect", effect)]
    if same:
        lines.append(("Also listed as that", "; ".join(same)))
    lines.append(("Stays the same", "every transaction, its category and every total"))
    return lines
