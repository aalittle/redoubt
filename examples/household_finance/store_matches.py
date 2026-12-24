"""Two names that a person says are one store, such as `AMZN MKTP CA` and `AMAZON.CA` (ADR 0042).

`stores.py` joins the names that show by themselves that they belong together. These are the others.
A match changes no transaction: it only changes which names are counted as one store, so taking it
back puts everything as it was.
"""

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Annotated

import psycopg
from psycopg.rows import TupleRow
from pydantic import BaseModel, ConfigDict, Field, model_validator

from household_finance.generator.profiles import format_cents
from household_finance.importer import normalize
from household_finance.stores import Same, Stores, group_stores, store_name
from redoubt.approvals import ApplyContext, ApplyError, Change

Connection = psycopg.Connection[TupleRow]
MATCH, UNMATCH = "match_stores", "unmatch_stores"
StoreName = Annotated[str, Field(min_length=1, max_length=400)]
MOST_LIKE_IT = 5  # names to offer when there is no store with the one that was typed


class _Pair(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StoreName
    store: StoreName  # what both are called from then on

    @model_validator(mode="after")
    def two_names(self) -> "_Pair":
        if self.name == self.store:
            raise ValueError("a store can't be matched with itself")
        return self


class MatchStores(_Pair):
    """Count `name` as `store`. Both are names the pack already gives to a store."""


class UnmatchStores(_Pair):
    """Take a match back. It holds the names too, so that the person sees which one it is."""

    match: int = Field(ge=1)


@dataclass(frozen=True)
class StoredMatch:
    id: int
    name: str
    store: str
    names: tuple[str, ...]
    created: datetime


def stored_matches(conn: Connection) -> list[StoredMatch]:
    """The matches in use, oldest first."""
    rows = conn.execute(
        "select id, name, store, names, created_at from store_match where removed_at is null"
        " order by id"
    ).fetchall()
    return [StoredMatch(i, name, store, tuple(names), at) for i, name, store, names, at in rows]


def descriptions(conn: Connection) -> list[str]:
    """From every transaction, so that giving some a category doesn't change what a store is."""
    rows = conn.execute("select distinct norm_description from txn").fetchall()
    return [str(row[0]) for row in rows]


def stores_now(conn: Connection) -> Stores:
    return group_stores(
        descriptions(conn), [Same(one.store, one.names) for one in stored_matches(conn)]
    )


def matched_names(conn: Connection) -> dict[str, str]:
    """Each name that only an approved match put in its store -> what the store is called. No name
    is here that a person didn't approve, so what a rule reaches can't grow by itself."""
    matches = stored_matches(conn)
    if not matches:
        return {}
    apart = _by_name(group_stores(descriptions(conn)))
    joined = _by_name(stores_now(conn))
    return {
        name: joined[name].upper()
        for one in matches
        for name in one.names
        if name in joined and apart[name] != joined[name]
    }


def _by_name(stores: Stores) -> dict[str, str]:
    """Each way a store's name is written -> what the store is called."""
    return {
        store_name(written): store for store, ways in stores.spellings.items() for written in ways
    }


def find_store(stores: Stores, text: str) -> str:
    """The store that a person means by any of the ways its name is written. Raises ValueError with
    a message for them."""
    typed = normalize(text)
    if typed.lower() in stores.spellings:
        return typed.lower()
    names = _by_name(stores)
    if typed and (found := names.get(store_name(typed))) is not None:
        return found
    like = [store.upper() for store in stores.spellings if typed and typed.lower() in store]
    hint = f"; there is {', '.join(like[:MOST_LIKE_IT])}" if like else ""
    raise ValueError(f"there is no store called {typed.upper()!r}{hint}")


# --- applying ---


def apply_match_stores(
    conn: Connection, context: ApplyContext, payload: MatchStores
) -> Sequence[Change]:
    # One at a time, or two approved together could each miss the other.
    conn.execute("lock table store_match in share row exclusive mode")
    now = stores_now(conn).spellings
    for name in (payload.name, payload.store):
        if name not in now:
            raise ApplyError(
                f"there is no store called {name.upper()!r} now; it may be part of another one"
            )
    # Only what the names show by themselves. What an earlier match added belongs to that match, or
    # taking that one back would change nothing.
    apart = group_stores(descriptions(conn))
    called = _by_name(apart)
    names = {payload.name, payload.store}
    for name in (payload.name, payload.store):
        ways = apart.spellings.get(called.get(name, name), ())
        names |= {store_name(written) for written in ways}
    row = conn.execute(
        "insert into store_match (name, store, names, proposal_id) values (%s, %s, %s, %s)"
        " returning id",
        (payload.name, payload.store, sorted(names), context.proposal_id),
    ).fetchone()
    assert row is not None
    return [Change("store_match", str(row[0]), None, payload.model_dump(mode="json"))]


def apply_unmatch_stores(
    conn: Connection, context: ApplyContext, payload: UnmatchStores
) -> Sequence[Change]:
    conn.execute("lock table store_match in share row exclusive mode")
    # As the jobs do, or one that is running could add a suggestion from this match afterwards.
    conn.execute("lock table category_suggestion in share row exclusive mode")
    ways = stores_now(conn).spellings.get(_called_now(conn, payload.store), ())
    row = conn.execute(
        "update store_match set removed_at = now() where id = %s and removed_at is null"
        " and (name, store) = (%s, %s) returning id",
        (payload.match, payload.name, payload.store),
    ).fetchone()
    if row is None:
        raise ApplyError("that match is not in use any more")
    # What code suggests for this store may rest on the match. The next look finds the rest again.
    conn.execute(
        "delete from category_suggestion s using txn t where t.id = s.txn_id"
        " and s.status = 'pending' and s.source in ('rule', 'store')"
        " and t.norm_description = any(%s)",
        (list(ways),),
    )
    before = {"name": payload.name, "store": payload.store}
    return [Change("store_match", str(payload.match), before, {"removed": True})]


def _called_now(conn: Connection, store: str) -> str:
    """A later match may have given the store another name."""
    return _by_name(stores_now(conn)).get(store, store)


# --- describing, for the approval card ---


@dataclass
class _Seen:
    """What there is at one store."""

    transactions: int = 0
    cents_out: int = 0
    cents_in: int = 0
    days: list[date] = field(default_factory=list[date])
    categories: set[str] = field(default_factory=set[str])


def _seen(conn: Connection, ways: Collection[str]) -> _Seen:
    seen = _Seen()
    for count, out, back, first, last, category in conn.execute(
        "select count(*), coalesce(sum(t.amount_cents) filter (where t.amount_cents < 0), 0),"
        " coalesce(sum(t.amount_cents) filter (where t.amount_cents > 0), 0),"
        " min(t.posted_on), max(t.posted_on), c.name"
        " from txn t left join category c on c.id = t.category_id"
        " where t.superseded_by is null and t.norm_description = any(%s) group by c.name",
        (list(ways),),
    ).fetchall():
        seen.transactions += count
        seen.cents_out += int(out)
        seen.cents_in += int(back)
        seen.days += [first, last]
        if category is not None:
            seen.categories.add(category)
    return seen


def _said(seen: _Seen) -> str:
    if not seen.transactions:
        return "no transactions now"
    many = f"{seen.transactions} transaction{'' if seen.transactions == 1 else 's'}"
    money = [f"{format_cents(abs(c))} {way}" for c, way in _ways(seen) if c]
    first, last = min(seen.days), max(seen.days)
    when = f"on {first}" if first == last else f"from {first} to {last}"
    filed = f", filed under {', '.join(sorted(seen.categories))}" if seen.categories else ""
    return f"{many}, {' and '.join(money)}, {when}{filed}"


def _ways(seen: _Seen) -> Iterable[tuple[int, str]]:
    return ((seen.cents_out, "out"), (seen.cents_in, "in"))


def describe_match_stores(conn: Connection, payload: MatchStores) -> list[tuple[str, str]]:
    now = stores_now(conn).spellings
    lines: list[tuple[str, str]] = []
    categories: list[set[str]] = []
    for name in (payload.name, payload.store):
        if name not in now:
            return [("Effect", f"none: there is no store called {name.upper()} any more")]
        seen = _seen(conn, now[name])
        categories.append(seen.categories)
        lines.append((name.upper(), _said(seen)))
        # Every way, not only the first few: a wrong one would hide in what is left out.
        ways = sorted({store_name(written).upper() for written in now[name]} - {name.upper()})
        if ways:
            lines.append((f"{name.upper()} is also written", "; ".join(ways)))
    lines.append(
        ("If you approve", f"both are counted as one store, {payload.store.upper()}, everywhere")
    )
    if all(categories) and len(categories[0] | categories[1]) > 1:
        lines.append(
            ("Categories", "the two are filed differently, so the store will not suggest one")
        )
    lines.append(("Stays the same", "every transaction, its category and your total spending"))
    lines.append(("To take it back", "Remove it on the Agent screen"))
    return lines


def describe_unmatch_stores(conn: Connection, payload: UnmatchStores) -> list[tuple[str, str]]:
    if payload.match not in {one.id for one in stored_matches(conn)}:
        return [("Effect", "none: that match is not in use any more")]
    return [
        ("Effect", f"{payload.name.upper()} is a store of its own again"),
        ("Stays the same", "every transaction, its category and your total spending"),
        (
            "Suggestions",
            "those from rules and past purchases there are dropped; look for them again",
        ),
    ]
