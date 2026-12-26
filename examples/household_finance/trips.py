"""Trips and projects: purchases of any category that a person says belong together (ADR 0063).

A purchase is in one at most, and keeps its category. Which ones belong is never worked out from the
dates alone, because rent and bills fall on those days too.
"""

import unicodedata
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Annotated
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from household_finance.generator.profiles import format_cents
from household_finance.splits import Purchase, purchases_where
from household_finance.stores import normalize
from household_finance.trip_names import core
from redoubt.approvals import ApplyContext, ApplyError, Change

Connection = psycopg.Connection[TupleRow]
ADD, PUT, TAKE_OUT, REMOVE = "add_trip", "put_in_trip", "take_out_of_trip", "remove_trip"
MOST = 1000  # purchases in one trip, so that removing it is one proposal a person can read
LONGEST = 366 * 5  # days


def _name(text: str) -> str:
    text = normalize(text)
    if not 1 <= len(text) <= 40 or not any(unicodedata.category(ch)[0] == "L" for ch in text):
        raise ValueError("a name has 1 to 40 characters, and a letter in it")
    return text


Name = Annotated[str, AfterValidator(_name)]
Txns = Annotated[list[UUID], Field(max_length=MOST)]


class AddTrip(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    first: date
    last: date

    @model_validator(mode="after")
    def in_order(self) -> "AddTrip":
        if not 0 <= (self.last - self.first).days <= LONGEST:
            raise ValueError("the last day comes after the first, and at most 5 years after it")
        return self


class TripPurchases(BaseModel):
    """For putting purchases in a trip, for taking them out, and for removing the trip. Then the
    purchases are what the person saw in it: if that has changed since, it is not removed."""

    model_config = ConfigDict(extra="forbid")
    trip: Name
    trip_id: int  # so that one made later with the same name is not taken for it
    txns: Txns

    @model_validator(mode="after")
    def no_repeats(self) -> "TripPurchases":
        if len(set(self.txns)) != len(self.txns):
            raise ValueError("a purchase is listed twice")
        return self


@dataclass(frozen=True)
class Trip:
    id: int
    name: str
    first: date
    last: date


# What counts in a total, or lowers one: a posted purchase, or money back that has a category. A
# pending one is another row once it has posted, and its place in the trip would be lost.
_CAN_BE_IN = (
    "t.superseded_by is null and t.transfer_pair_id is null and t.status = 'posted'"
    " and t.in_totals and c.name is distinct from 'Income' and c.in_totals is not false"
    " and (t.amount_cents < 0"
    " or (t.amount_cents > 0 and t.category_id is not null and a.kind <> 'savings'))"
)


def trips(conn: Connection) -> list[Trip]:
    """The newest first."""
    rows = conn.execute(
        "select id, name, first_day, last_day from trip order by first_day desc, name"
    ).fetchall()
    return [Trip(*row) for row in rows]


def find_trip(conn: Connection, name: str) -> Trip | None:
    wanted = normalize(name).lower()
    return next((trip for trip in trips(conn) if trip.name.lower() == wanted), None)


def purchases_in(conn: Connection, trip: Trip) -> list[Purchase]:
    return purchases_where(conn, "t.trip_id = %s", trip.id, most=MOST + 1)


def can_be_in(
    conn: Connection, trip: Trip | None = None, text: str = "", most: int = 100
) -> list[Purchase]:
    """The newest purchases that are in no trip: those on the days of `trip`, or of any day."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    where = f"{_CAN_BE_IN} and t.trip_id is null and t.norm_description ilike %s"
    if trip is None:
        return purchases_where(conn, where, f"%{escaped}%", most=most)
    days = f"{where} and t.posted_on between %s and %s"
    return purchases_where(conn, days, f"%{escaped}%", trip.first, trip.last, most=most)


def on_its_days(conn: Connection, most_trips: int = 10) -> dict[Trip, dict[str, list[Purchase]]]:
    """What was bought on the days of each of the newest trips and is in none, by category. A split
    purchase is under the category that is left of it."""
    found: dict[Trip, dict[str, list[Purchase]]] = {}
    for trip in trips(conn)[:most_trips]:
        groups: defaultdict[str, list[Purchase]] = defaultdict(list)
        purchases = can_be_in(conn, trip, most=MOST + 1)
        if len(purchases) > MOST:
            continue  # too many to put in at once; one by one still works
        for one in purchases:
            groups[one.category or "No category yet"].append(one)
        if groups:
            found[trip] = dict(sorted(groups.items()))
    return found


def counted(conn: Connection, purchases: Sequence[Purchase]) -> dict[UUID, int]:
    """What each counts for in a total, in cents: 0 for one that was left out after it went in."""
    rows = conn.execute(
        "select id, (spend * 100)::bigint from txn_spend where id = any(%s)",
        ([one.id for one in purchases],),
    ).fetchall()
    return dict(rows)


def total(conn: Connection, purchases: Sequence[Purchase]) -> int:
    return sum(counted(conn, purchases).values())


def _named(conn: Connection, payload: "TripPurchases") -> Trip | None:
    return next((trip for trip in trips(conn) if trip.id == payload.trip_id), None)


def _hold(conn: Connection, payload: "TripPurchases") -> Trip:
    """The trip, held until the end of the transaction, so two approvals can't both change it."""
    row = conn.execute(
        "select id, name, first_day, last_day from trip where id = %s for update",
        (payload.trip_id,),
    ).fetchone()
    if row is None:
        raise ApplyError(f"there is no trip named {payload.trip!r} any more")
    return Trip(*row)


def why_not_added(conn: Connection, payload: AddTrip) -> str | None:
    if (found := find_trip(conn, payload.name)) is not None:
        return f"there is one named {found.name!r} already"
    like = next((one for one in trips(conn) if core(one.name) == core(payload.name)), None)
    if like is not None:
        return f"Ask could not tell it from {like.name!r}; choose a name with another word in it"
    return None


def why_not_put(conn: Connection, payload: TripPurchases) -> str | None:
    """Why these can't go in, or None. The caller holds the trip, if it will write."""
    trip = _named(conn, payload)
    if trip is None:
        return f"there is no trip named {payload.trip!r} any more"
    if not payload.txns:
        return "choose a purchase"
    where = f"{_CAN_BE_IN} and t.trip_id is null and t.id = any(%s)"
    if len(purchases_where(conn, where, payload.txns, most=MOST)) != len(payload.txns):
        return (
            "a purchase can go in once it has posted, if a total counts it and it is in no other"
            " trip"
        )
    if len(purchases_in(conn, trip)) + len(payload.txns) > MOST:
        return f"a trip has room for {MOST} purchases"
    return None


def why_not_taken(conn: Connection, payload: TripPurchases) -> str | None:
    trip = _named(conn, payload)
    if trip is None:
        return f"there is no trip named {payload.trip!r} any more"
    there = {one.id for one in purchases_in(conn, trip)}
    if not payload.txns or not set(payload.txns) <= there:
        return "that purchase is not in it any more"
    return None


def why_not_removed(conn: Connection, payload: TripPurchases) -> str | None:
    trip = _named(conn, payload)
    if trip is None:
        return f"there is no trip named {payload.trip!r} any more"
    if {one.id for one in purchases_in(conn, trip)} != set(payload.txns):
        return "what is in it has changed since; look at it again"
    return None


def apply_add(conn: Connection, context: ApplyContext, payload: AddTrip) -> Sequence[Change]:
    conn.execute("lock table trip in share row exclusive mode")  # two names may be alike
    if (why := why_not_added(conn, payload)) is not None:
        raise ApplyError(why)
    row = conn.execute(
        "insert into trip (name, first_day, last_day, proposal_id) values (%s, %s, %s, %s)"
        " on conflict do nothing returning id",
        (payload.name, payload.first, payload.last, context.proposal_id),
    ).fetchone()
    if row is None:
        raise ApplyError(f"there is one named {payload.name!r} already")
    return [Change("trip", str(row[0]), None, payload.model_dump(mode="json"))]


def _move(
    conn: Connection, txns: Sequence[UUID], before: int | None, after: int | None
) -> list[Change]:
    rows = conn.execute(
        "update txn set trip_id = %s where id = any(%s) and trip_id is not distinct from %s"
        " returning id",
        (after, list(txns), before),
    ).fetchall()
    if len(rows) != len(txns):
        raise ApplyError("one of these purchases has changed since; look at it again")
    return [
        Change("txn", str(txn), {"trip_id": before}, {"trip_id": after}) for (txn,) in sorted(rows)
    ]


def _hold_purchases(conn: Connection, txns: Sequence[UUID]) -> None:
    conn.execute(
        "select 1 from txn where id = any(%s) order by id for no key update", (list(txns),)
    )


def apply_put(conn: Connection, context: ApplyContext, payload: TripPurchases) -> Sequence[Change]:
    trip = _hold(conn, payload)
    _hold_purchases(conn, payload.txns)
    if (why := why_not_put(conn, payload)) is not None:
        raise ApplyError(why)
    return _move(conn, payload.txns, None, trip.id)


def apply_take_out(
    conn: Connection, context: ApplyContext, payload: TripPurchases
) -> Sequence[Change]:
    trip = _hold(conn, payload)
    _hold_purchases(conn, payload.txns)
    if (why := why_not_taken(conn, payload)) is not None:
        raise ApplyError(why)
    return _move(conn, payload.txns, trip.id, None)


def apply_remove(
    conn: Connection, context: ApplyContext, payload: TripPurchases
) -> Sequence[Change]:
    trip = _hold(conn, payload)
    _hold_purchases(conn, payload.txns)
    if (why := why_not_removed(conn, payload)) is not None:
        raise ApplyError(why)
    changes = _move(conn, payload.txns, trip.id, None)
    conn.execute("delete from trip where id = %s", (trip.id,))
    before = AddTrip(name=trip.name, first=trip.first, last=trip.last).model_dump(mode="json")
    return [*changes, Change("trip", str(trip.id), before, None)]


def of_it(one: Purchase, counts: Mapping[UUID, int]) -> str:
    """What to say after a purchase's amount when a total counts something else."""
    count = counts.get(one.id, 0)
    return "" if count == one.cents else f" ({format_cents(count)} of it counts)"


def days(trip: Trip | AddTrip) -> str:
    return f"{trip.first.isoformat()} to {trip.last.isoformat()}"


def _lines(conn: Connection, purchases: Sequence[Purchase]) -> list[tuple[str, str]]:
    """Every one of them, because dates or a category can bring in what doesn't belong."""
    counts = counted(conn, purchases)
    return [
        (
            f"{one.on.isoformat()}, {one.category or 'no category yet'}",
            f"{one.description}, {format_cents(one.cents)}{of_it(one, counts)}",
        )
        for one in purchases
    ]


def describe_add(conn: Connection, payload: AddTrip) -> list[tuple[str, str]]:
    card = [("Trip or project", payload.name), ("Days", days(payload))]
    if (why := why_not_added(conn, payload)) is not None:
        return [*card, ("Can't be approved", why)]
    return [*card, ("Effect", "a new name, with nothing in it yet")]


def _about(conn: Connection, payload: TripPurchases, why: str | None) -> list[tuple[str, str]]:
    trip = _named(conn, payload)
    if trip is None or why is not None:
        return [("Trip or project", payload.trip), ("Can't be approved", why or "it is gone")]
    return [("Trip or project", trip.name), ("Days", days(trip))]


def _described(
    conn: Connection, payload: TripPurchases, why: str | None, after: int
) -> list[tuple[str, str]]:
    """`after` is 1 when they go in and -1 when they come out."""
    about = _about(conn, payload, why)
    trip = _named(conn, payload)
    if trip is None or why is not None:
        return about
    moved = purchases_where(conn, "t.id = any(%s)", payload.txns, most=MOST)
    now, change = total(conn, purchases_in(conn, trip)), after * total(conn, moved)
    return [
        *about,
        *_lines(conn, moved),
        ("Its total", f"{format_cents(now)}, then {format_cents(now + change)}"),
        ("Categories and other totals", "stay the same"),
    ]


def describe_put(conn: Connection, payload: TripPurchases) -> list[tuple[str, str]]:
    return _described(conn, payload, why_not_put(conn, payload), 1)


def describe_take_out(conn: Connection, payload: TripPurchases) -> list[tuple[str, str]]:
    return _described(conn, payload, why_not_taken(conn, payload), -1)


def describe_remove(conn: Connection, payload: TripPurchases) -> list[tuple[str, str]]:
    why = why_not_removed(conn, payload)
    about = _about(conn, payload, why)
    if why is not None:
        return about
    many = len(payload.txns)
    said = "nothing is in it" if not many else f"{many} purchase{'s' if many > 1 else ''} in it"
    return [
        *about,
        ("What goes", f"the name, and that {said}" if many else f"the name; {said}"),
        ("Purchases, categories and other totals", "stay as they are"),
    ]


def draft(trip: Trip, txns: Sequence[UUID]) -> dict[str, object]:
    return TripPurchases(trip=trip.name, trip_id=trip.id, txns=list(txns)).model_dump(mode="json")
