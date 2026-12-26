"""The forms for trips and projects. Each only asks: a person approves it in Review."""

from collections.abc import Mapping, Sequence
from uuid import UUID

from pydantic import ValidationError

from household_finance.generator.profiles import format_cents
from household_finance.splits import labels
from household_finance.trips import (
    ADD,
    PUT,
    REMOVE,
    TAKE_OUT,
    AddTrip,
    Connection,
    Trip,
    TripPurchases,
    can_be_in,
    draft,
    find_trip,
    on_its_days,
    purchases_in,
    total,
    trips,
    why_not_added,
    why_not_put,
    why_not_taken,
)
from redoubt.surface import Draft, FormField, Section, SurfaceError

GONE = "that is not in the list any more; look at the page again"


def new_trip(conn: Connection, name: str, first: str, last: str) -> AddTrip:
    """From what a person typed. ValueError has words for them."""
    try:
        payload = AddTrip.model_validate(
            {"name": name, "first": first.strip(), "last": last.strip()}
        )
    except ValidationError as error:
        problem = error.errors()[0]
        if problem["loc"] and problem["loc"][0] in ("first", "last"):
            raise ValueError("a day looks like 2026-10-03") from None
        raise ValueError(problem["msg"].removeprefix("Value error, ")) from None
    if (why := why_not_added(conn, payload)) is not None:
        raise ValueError(why)
    return payload


def _chosen(conn: Connection, values: Mapping[str, str]) -> Trip:
    trip = find_trip(conn, values.get("trip", ""))
    if trip is None:
        raise SurfaceError(GONE)
    return trip


class AddTripForm:
    name = ADD
    title = "Name a trip or project"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        return [
            FormField("name", "Its name", "Such as Lisbon, or Kitchen renovation."),
            FormField("first", "The first day", "Such as 2026-10-03."),
            FormField("last", "The last day", "A purchase from another day can be in it too."),
        ]

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        try:
            typed = (values.get(name, "") for name in ("name", "first", "last"))
            payload = new_trip(conn, *typed)
        except ValueError as error:
            raise SurfaceError(str(error)) from None
        return Draft(ADD, payload.model_dump(mode="json"), 1)


def _groups(conn: Connection) -> tuple[dict[str, tuple[Trip, list[UUID]]], list[Section]]:
    """Each trip's days, by category, by what to call it in a list. Rent paid on those days is in
    the list too, so a person chooses which categories belong."""
    found: dict[str, tuple[Trip, list[UUID]]] = {}
    sections: list[Section] = []
    for trip, groups in on_its_days(conn).items():
        under: list[str] = []
        for category, purchases in groups.items():
            many = f"{len(purchases)} purchase{'s' if len(purchases) > 1 else ''}"
            label = f"{trip.name}: {category}, {many}, {format_cents(total(conn, purchases))}"
            found[label] = trip, [one.id for one in purchases]
            under.append(label)
        sections.append(Section(trip.name, under))
    return found, sections


class TripDaysForm:
    name = "trip_days"
    title = "Put a category's purchases in a trip"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        found, sections = _groups(conn)
        if not found:
            return []
        help_text = (
            "What was bought on its days and is in no trip. You see each one before you approve."
        )
        return [
            FormField("purchases", "Purchases", help_text, options=tuple(found), sections=sections)
        ]

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        chosen = _groups(conn)[0].get(values.get("purchases", ""))
        if chosen is None:
            raise SurfaceError(GONE)
        trip, txns = chosen
        return Draft(PUT, draft(trip, txns), len(txns))


class TripPurchaseForm:
    name = PUT
    title = "Put one purchase in a trip"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        names, purchases = tuple(t.name for t in trips(conn)), tuple(labels(can_be_in(conn)))
        if not names or not purchases:
            return []
        help_text = "The newest 100. For an older one: redoubt trip find, in the terminal."
        return [
            FormField("trip", "Trip or project", options=names),
            FormField("purchase", "Purchase", help_text, options=purchases),
        ]

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        trip = _chosen(conn, values)
        purchase = labels(can_be_in(conn)).get(values.get("purchase", ""))
        if purchase is None:
            raise SurfaceError(GONE)
        payload = draft(trip, [purchase.id])
        if (why := why_not_put(conn, TripPurchases.model_validate(payload))) is not None:
            raise SurfaceError(why)
        return Draft(PUT, payload, 1)


class TakeOutForm:
    """Filled in by the button on a trip's row, so there is nothing to type."""

    name = TAKE_OUT
    title = "Take a purchase out of a trip"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        return []

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        trip = _chosen(conn, values)
        try:
            txn = UUID(values.get("id", ""))
        except ValueError:
            raise SurfaceError("choose a purchase") from None
        payload = draft(trip, [txn])
        if (why := why_not_taken(conn, TripPurchases.model_validate(payload))) is not None:
            raise SurfaceError(why)
        return Draft(TAKE_OUT, payload, 1)


class RemoveTripForm:
    name = REMOVE
    title = "Remove a trip or project"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        names = tuple(trip.name for trip in trips(conn))
        help_text = "Its purchases stay, and keep their categories."
        return [FormField("trip", "Trip or project", help_text, options=names)] if names else []

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        trip = _chosen(conn, values)
        txns = [one.id for one in purchases_in(conn, trip)]
        return Draft(REMOVE, draft(trip, txns), len(txns) + 1)


TRIP_FORMS = (AddTripForm(), TripDaysForm(), TripPurchaseForm(), TakeOutForm(), RemoveTripForm())
