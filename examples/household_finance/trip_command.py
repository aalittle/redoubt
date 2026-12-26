"""`redoubt trip`: name a trip or project, and say which purchases belong to it."""

import argparse
from collections.abc import Callable, Mapping, Sequence
from uuid import UUID

from household_finance.categorize import (
    CategorizeError,
    add_member,
    pack_command,
    propose,
    proposed,
)
from household_finance.generator.profiles import format_cents
from household_finance.splits import Purchase
from household_finance.trip_forms import new_trip
from household_finance.trips import (
    ADD,
    PUT,
    REMOVE,
    TAKE_OUT,
    Connection,
    Trip,
    TripPurchases,
    can_be_in,
    counted,
    days,
    draft,
    find_trip,
    of_it,
    purchases_in,
    total,
    trips,
    why_not_put,
    why_not_taken,
)
from redoubt.ask import one_line, trace_dir
from redoubt.members import Member


def _trip(conn: Connection, name: str) -> Trip:
    trip = find_trip(conn, name)
    if trip is None:
        raise CategorizeError(f"there is no trip named {name!r}; see `redoubt trip list`")
    return trip


def _show(conn: Connection, purchases: Sequence[Purchase]) -> None:
    counts = counted(conn, purchases)
    for one in purchases:
        print(
            f"{one.id}  {one.on.isoformat()}  {format_cents(one.cents):>10}  "
            f"{one_line(one.description)}  ({one_line(one.category or 'no category')})"
            f"{of_it(one, counts)}"
        )


def _ask(
    conn: Connection, member: Member, kind: str, payload: Mapping[str, object], rows: int
) -> int:
    reason, source = "trip or project by hand", f"trip {kind}"
    return proposed(propose(conn, member, trace_dir(), kind, payload, reason, source, rows))


def run_add(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    try:
        payload = new_trip(conn, args.name, args.first, args.last)
    except ValueError as error:
        raise CategorizeError(str(error)) from None
    return _ask(conn, member, ADD, payload.model_dump(mode="json"), 1)


def run_list(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    found = trips(conn)
    for trip in found:
        there = purchases_in(conn, trip)
        amount = format_cents(total(conn, there))
        print(f"{one_line(trip.name)}  {days(trip)}  {len(there)} purchases  {amount}")
    if not found:
        print("There are no trips or projects yet.")
    return 0


def run_show(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    there = purchases_in(conn, _trip(conn, args.name))
    _show(conn, there)
    print(f"{len(there)} purchases, {format_cents(total(conn, there))} in all.")
    return 0


def run_find(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    trip = _trip(conn, args.name)
    most = 200
    if args.text is None:
        found, where = can_be_in(conn, trip, most=most), "on its days"
    else:
        found, where = can_be_in(conn, None, args.text, most=most), "with that in the name"
    _show(conn, found)
    if len(found) == most:
        print(f"These are the newest {most}.")
    if not found:
        print(f"There is no purchase {where} that can go in it and is in no trip.")
    return 0


def _some(
    kind: str, why_not: Callable[[Connection, TripPurchases], str | None]
) -> Callable[[Connection, Member, argparse.Namespace], int]:
    def run(conn: Connection, member: Member, args: argparse.Namespace) -> int:
        txns: list[UUID] = list(dict.fromkeys(args.txns))
        payload = draft(_trip(conn, args.name), txns)
        if (why := why_not(conn, TripPurchases.model_validate(payload))) is not None:
            raise CategorizeError(why)
        return _ask(conn, member, kind, payload, len(txns))

    return run


def run_remove(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    trip = _trip(conn, args.name)
    txns = [one.id for one in purchases_in(conn, trip)]
    return _ask(conn, member, REMOVE, draft(trip, txns), len(txns) + 1)


def configure(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Trips and projects: purchases of any category that belong together. Nothing changes until"
        " you approve."
    )
    actions = parser.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="propose a new one")
    add.add_argument("name", metavar="NAME")
    add.add_argument("first", metavar="FIRST-DAY", help="such as 2026-10-03")
    add.add_argument("last", metavar="LAST-DAY")
    add.set_defaults(handler=pack_command(run_add))
    listed = actions.add_parser("list", help="each one, and what it came to")
    listed.set_defaults(handler=pack_command(run_list))
    show = actions.add_parser("show", help="the purchases in one")
    show.add_argument("name", metavar="NAME")
    show.set_defaults(handler=pack_command(run_show))
    find = actions.add_parser(
        "find", help="purchases on its days that are in none, or of any day with TEXT in the name"
    )
    find.add_argument("name", metavar="NAME")
    find.add_argument("text", metavar="TEXT", nargs="?")
    find.set_defaults(handler=pack_command(run_find))
    put = actions.add_parser("put", help="propose to put purchases in it")
    put.set_defaults(handler=pack_command(_some(PUT, why_not_put)))
    take = actions.add_parser("take", help="propose to take purchases out of it")
    take.set_defaults(handler=pack_command(_some(TAKE_OUT, why_not_taken)))
    for action in (put, take):
        action.add_argument("name", metavar="NAME")
        help_text = "from `find` or `show`"
        action.add_argument("txns", nargs="+", type=UUID, metavar="ID", help=help_text)
    remove = actions.add_parser("remove", help="propose to remove one; its purchases stay")
    remove.add_argument("name", metavar="NAME")
    remove.set_defaults(handler=pack_command(run_remove))
    for action in (add, listed, show, find, put, take, remove):
        add_member(action)
