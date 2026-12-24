"""`redoubt store`: say that two names are one store, list what was said, and take it back."""

import argparse

import psycopg
from psycopg.rows import TupleRow

from household_finance.categorize import (
    CategorizeError,
    add_member,
    pack_command,
    propose,
    proposed,
)
from household_finance.store_matches import (
    MATCH,
    UNMATCH,
    find_store,
    stored_matches,
    stores_now,
)
from household_finance.suggest_matches import run_suggest
from redoubt.ask import one_line, trace_dir
from redoubt.members import Member

Connection = psycopg.Connection[TupleRow]


def run_match(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    stores = stores_now(conn)
    try:
        name, store = find_store(stores, args.name), find_store(stores, args.store)
    except ValueError as error:
        raise CategorizeError(str(error)) from None
    if name == store:
        raise CategorizeError(f"those are one store already: {store.upper()}")
    payload = {"name": name, "store": store}
    return proposed(
        propose(conn, member, trace_dir(), MATCH, payload, "set by hand", "store match", 1)
    )


def run_unmatch(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    chosen = next((one for one in stored_matches(conn) if one.id == args.match), None)
    if chosen is None:
        raise CategorizeError(f"there is no match {args.match}; see `redoubt store list`")
    payload = {"match": chosen.id, "name": chosen.name, "store": chosen.store}
    return proposed(
        propose(conn, member, trace_dir(), UNMATCH, payload, "set by hand", "store unmatch", 1)
    )


def run_list(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    matches = stored_matches(conn)
    for one in matches:
        print(f"{one.id}  {one_line(one.name.upper())}  is  {one_line(one.store.upper())}")
    if not matches:
        print("No names are matched. Those that the code joins by itself are not listed.")
    return 0


def configure(parser: argparse.ArgumentParser) -> None:
    parser.description = "Names that are one store. Nothing changes until you approve."
    actions = parser.add_subparsers(dest="action", required=True)
    match = actions.add_parser("match", help="propose that NAME is counted as STORE")
    match.add_argument("name", metavar="NAME")
    match.add_argument("store", metavar="STORE")
    match.set_defaults(handler=pack_command(run_match))
    unmatch = actions.add_parser("unmatch", help="propose to take a match back")
    unmatch.add_argument("match", type=int, metavar="ID", help="from `redoubt store list`")
    unmatch.set_defaults(handler=pack_command(run_unmatch))
    suggest = actions.add_parser(
        "suggest", help="ask the local model which names are one store; each is a proposal"
    )
    suggest.set_defaults(handler=pack_command(run_suggest))
    listed = actions.add_parser("list", help="the matches in use")
    listed.set_defaults(handler=pack_command(run_list))
    for action in (match, unmatch, suggest, listed):
        add_member(action)
