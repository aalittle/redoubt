"""`redoubt split`: take part of a purchase out into another category, and take that back."""

import argparse
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow
from pydantic import ValidationError

from household_finance.categorize import (
    CategorizeError,
    add_member,
    pack_command,
    propose,
    proposed,
)
from household_finance.generator.profiles import format_cents
from household_finance.splits import (
    SPLIT,
    UNSPLIT,
    Purchase,
    SplitPurchase,
    can_be_split,
    draft_split,
    draft_unsplit,
    find_purchase,
    split_now,
    to_cents,
    why_not_split,
)
from redoubt.ask import one_line, trace_dir
from redoubt.members import Member

Connection = psycopg.Connection[TupleRow]


def _show(purchase: Purchase) -> None:
    amount = format_cents(purchase.cents)
    print(
        f"{purchase.id}  {purchase.on.isoformat()}  {amount:>10}  "
        f"{one_line(purchase.description)}  ({one_line(purchase.category or 'no category')})"
    )
    if purchase.parts:
        for part in purchase.parts:
            print(f"    {format_cents(part.cents):>10}  {one_line(part.category)}")
        rest = one_line(purchase.category or "no category yet")
        print(f"    {format_cents(purchase.rest):>10}  {rest}, what is left")


def run_find(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    found = can_be_split(conn, args.text, most=20)
    for purchase in found:
        _show(purchase)
    if not found:
        print("No purchase that can be split has that in its name.")
    return 0


def run_list(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    found = split_now(conn)
    for purchase in found:
        _show(purchase)
    if not found:
        print("No purchase is split.")
    return 0


def run_add(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    words: list[str] = args.parts
    if len(words) % 2:
        raise CategorizeError("give each category its amount: CATEGORY AMOUNT")
    amounts: dict[str, int] = {}
    for name, amount in zip(words[::2], words[1::2], strict=True):
        if name in amounts:
            raise CategorizeError(f"{name!r} is listed twice")
        try:
            amounts[name] = to_cents(amount)
        except ValueError as error:
            raise CategorizeError(str(error)) from None
    try:
        payload = draft_split(args.txn, amounts)
    except ValidationError:
        raise CategorizeError("a category has 1 to 40 characters, and at most 20 parts") from None
    if (why := why_not_split(conn, SplitPurchase.model_validate(payload))) is not None:
        raise CategorizeError(why)
    return proposed(
        propose(conn, member, trace_dir(), SPLIT, payload, "split by hand", "split", len(amounts))
    )


def run_undo(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    purchase = find_purchase(conn, args.txn)
    if purchase is None or not purchase.parts:
        raise CategorizeError(f"purchase {args.txn} is not split; see `redoubt split list`")
    payload = draft_unsplit(purchase)
    return proposed(
        propose(
            conn,
            member,
            trace_dir(),
            UNSPLIT,
            payload,
            "split taken back by hand",
            "split undo",
            len(purchase.parts),
        )
    )


def configure(parser: argparse.ArgumentParser) -> None:
    parser.description = "Split one purchase between categories. Nothing changes until you approve."
    actions = parser.add_subparsers(dest="action", required=True)
    find = actions.add_parser("find", help="the newest purchases with TEXT in their name")
    find.add_argument("text", metavar="TEXT")
    find.set_defaults(handler=pack_command(run_find))
    add = actions.add_parser(
        "add", help="propose to take amounts out of a purchase; the rest keeps its category"
    )
    add.add_argument("txn", type=UUID, metavar="ID", help="from `redoubt split find`")
    add.add_argument("parts", nargs="+", metavar="CATEGORY AMOUNT")
    add.set_defaults(handler=pack_command(run_add))
    undo = actions.add_parser("undo", help="propose to take a split back")
    undo.add_argument("txn", type=UUID, metavar="ID", help="from `redoubt split list`")
    undo.set_defaults(handler=pack_command(run_undo))
    listed = actions.add_parser("list", help="the purchases that are split")
    listed.set_defaults(handler=pack_command(run_list))
    for action in (find, add, undo, listed):
        add_member(action)
