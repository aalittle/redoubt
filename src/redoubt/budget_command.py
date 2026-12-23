"""`redoubt budget` and `redoubt cloud`: what models may use, and whether to ask a cloud one."""

import argparse
import sys
from datetime import UTC, datetime
from uuid import uuid4

import psycopg

from redoubt.ask import one_line, trace_dir
from redoubt.db.command import command_connection
from redoubt.db.settings import SettingsError
from redoubt.members import Member, MemberError, find_member
from redoubt.review import Commands, add_member_option
from redoubt.routing import Used, usage
from redoubt.sessions import IDLE_AFTER, Connection
from redoubt.trace import Blocked, Notice, TraceError, TraceWriter, trace_path

CLOUD_MEANS = (
    "`redoubt ask --route api` may now send that one question to Cohere, with the names of your"
    " categories and accounts, the rows its queries return, and the notes your agents remember."
    " It works only in a household of made-up data."
)


class _NotAllowed(Exception):
    """The message is safe to show."""


def _tokens(text: str) -> int | None:
    """`default` clears a cap that was set."""
    if text == "default":
        return None
    try:
        value = int(text)
    except ValueError:
        value = -1
    if not 0 <= value <= 10**12:
        raise argparse.ArgumentTypeError("give a whole number of tokens, or `default`")
    return value


def add_budget_commands(commands: Commands) -> None:
    budget = commands.add_parser("budget", help="how much of your token caps is used")
    budget.add_argument(
        "--set", dest="route", choices=("local", "api"), help="set a cap on this route (owners)"
    )
    budget.add_argument("--session", type=_tokens, default=..., metavar="TOKENS")
    budget.add_argument("--month", type=_tokens, default=..., metavar="TOKENS")
    budget.add_argument("--for", dest="whose", metavar="MEMBER", help="whose cap; default: yours")
    add_member_option(budget)
    budget.set_defaults(handler=run_budget)
    cloud = commands.add_parser("cloud", help="let your own questions be sent to a cloud model")
    cloud.add_argument("state", choices=("on", "off", "status"))
    add_member_option(cloud)
    cloud.set_defaults(handler=run_cloud)


def _lines(route: str, used: list[Used]) -> list[str]:
    name = "Local model" if route == "local" else "Cloud model"
    return [
        f"{name}, this {item.scope}: {item.used:,}"
        + (" (no cap)" if item.cap is None else f" of {item.cap:,} tokens ({item.percent:.0f}%)")
        for item in used
    ]


def _open_session(conn: Connection, member: Member) -> object:
    """Looks without joining: seeing the budget must not keep a session open."""
    row = conn.execute(
        "select id from session where membership_id = %s and surface = 'cli' and ended_at is null"
        " and last_used_at > now() - %s::interval order by last_used_at desc limit 1",
        (member.id, IDLE_AFTER),
    ).fetchone()
    return None if row is None else row[0]


def _set_cap(conn: Connection, member: Member, args: argparse.Namespace, trace: TraceWriter) -> str:
    target = find_member(conn, args.whose) if args.whose else member
    if member.role != "owner":
        why = "only an owner may set a cap"
        trace.emit(Blocked, what="role", detail=why, by=member.id)
        raise _NotAllowed(why)
    changes = {
        column: value
        for column, value in (("session_tokens", args.session), ("month_tokens", args.month))
        if value is not ...
    }
    if not changes:
        raise _NotAllowed("give --session, --month or both")
    with conn.transaction():
        conn.execute(
            "insert into budget_cap (membership_id, route) values (%s, %s) on conflict do nothing",
            (target.id, args.route),
        )
        for column, value in changes.items():  # two fixed names, never what was typed
            conn.execute(
                f"update budget_cap set {column} = %s"
                " where membership_id = %s and route = %s".encode(),
                (value, target.id, args.route),
            )
        text = f"{member.id} set {args.route} caps of {target.id}: {changes}"
        trace.emit(Notice, text=text)  # last, so a cap that can't be traced is not set
    return "Set."


def run_budget(args: argparse.Namespace) -> int:
    root = trace_dir()
    try:
        with command_connection("budget", root) as conn:
            member = find_member(conn, args.member)
            if args.route is not None:
                trace_id = uuid4()
                path = trace_path(root, trace_id, datetime.now(UTC).date())
                with TraceWriter(path, trace_id) as trace:
                    print(_set_cap(conn, member, args, trace))
                return 0
            if args.whose or args.session is not ... or args.month is not ...:
                raise _NotAllowed("--session, --month and --for go with --set")
            session = _open_session(conn, member)
            for route in ("local", "api"):
                print("\n".join(_lines(route, usage(conn, member.id, session, route))))
    except (_NotAllowed, MemberError, SettingsError, TraceError, psycopg.Error) as error:
        print(f"error: {one_line(str(error))}", file=sys.stderr)
        return 1
    return 0


def run_cloud(args: argparse.Namespace) -> int:
    """Each member decides for themselves, whatever their role: it is their question that leaves."""
    root = trace_dir()
    try:
        with command_connection("cloud", root) as conn:
            member = find_member(conn, args.member)
            if args.state != "status":
                on = args.state == "on"
                trace_id = uuid4()
                path = trace_path(root, trace_id, datetime.now(UTC).date())
                with TraceWriter(path, trace_id) as trace, conn.transaction():
                    conn.execute(
                        "update membership set api_opt_in = %s where id = %s", (on, member.id)
                    )
                    trace.emit(Notice, text=f"{member.id} turned the cloud model {args.state}")
            row = conn.execute(
                "select m.api_opt_in, h.data_origin from membership m"
                " join household h on h.id = m.household_id where m.id = %s",
                (member.id,),
            ).fetchone()
            assert row is not None  # find_member just found them
            print(f"The cloud model is {'on' if row[0] else 'off'} for {one_line(member.name)}.")
            if row[0]:
                print(CLOUD_MEANS)
            if row[0] and row[1] != "synthetic":
                print("This household has real data, so nothing will be sent.")
    except (MemberError, SettingsError, TraceError, psycopg.Error) as error:
        print(f"error: {one_line(str(error))}", file=sys.stderr)
        return 1
    return 0
