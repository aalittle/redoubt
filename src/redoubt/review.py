"""`redoubt proposals`, `approve` and `reject`: a person decides what gets written.

The card is part of the attack surface. A model may have written the reason, and a merchant name
may be in the payload. So every value is printed as JSON after a label, with control characters
removed and each continued line marked, and a model's reason is labelled as one.
"""

import argparse
import json
import shutil
import sys
import unicodedata
from collections.abc import Callable
from typing import TextIO
from uuid import UUID

import psycopg

from redoubt.agents import Registry, RegistryError
from redoubt.approvals import Kinds, Outcome, PendingProposal, approve, list_pending, reject
from redoubt.ask import one_line, trace_dir
from redoubt.db.command import command_connection, record_failure
from redoubt.db.errors import LOST, is_lost
from redoubt.db.packs import discover_packs
from redoubt.db.settings import SettingsError
from redoubt.injection import strip_controls_value
from redoubt.members import MemberError, find_member
from redoubt.trace import TraceError

# `type` is evaluated only when used: at run time this argparse class can't take [...].
type Commands = argparse._SubParsersAction[argparse.ArgumentParser]  # pyright: ignore[reportPrivateUsage]


# Letters that draw as blank space, so a value could look empty. Shown as escapes instead.
LONG_PAYLOAD = 1000  # characters
_BLANK_LETTERS = "\u115f\u1160\u2800\u3164\uffa0"


def add_review_commands(commands: Commands) -> None:
    listing = commands.add_parser("proposals", help="list the changes waiting for a decision")
    listing.set_defaults(handler=run_proposals)
    listing.add_argument("--full", action="store_true", help="show long payloads in full")
    for name, text, handler in (
        ("approve", "apply proposed changes (owners only, for household data)", run_approve),
        ("reject", "close proposed changes without applying them", run_reject),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("ids", nargs="+", type=UUID, metavar="ID", help="a proposal's full id")
        command.add_argument("--note", help="why, kept with the decision")
        command.set_defaults(handler=handler)
        add_member_option(command)
    add_member_option(listing)


def add_member_option(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--as",
        dest="member",
        metavar="MEMBER",
        help="who you are; needed when the household has several members (this is not a login)",
    )


def installed_kinds() -> Kinds:
    registry = Registry()
    for pack in discover_packs():
        if pack.build is not None:
            registry.add_pack(pack.build())
    return registry.proposal_kinds


def _width(char: str) -> int:
    return 2 if unicodedata.east_asian_width(char) in "WF" else 1


def labelled(label: str, value: object) -> list[str]:
    """One labelled value, as JSON, wrapped here rather than by the terminal.

    Text padded with spaces to the terminal's width would otherwise wrap into what looks like
    another line of the card. Wrapping here puts a `|` before every continued line. JSON quotes
    show where text starts and ends, tell "5" from 5, and turn line breaks into \\n.
    """
    text = json.dumps(strip_controls_value(value), ensure_ascii=False)
    for char in _BLANK_LETTERS:
        text = text.replace(char, f"\\u{ord(char):04x}")
    room = max(shutil.get_terminal_size().columns, 40) - 1
    lines: list[str] = []
    line, used = f"  {label}: ", len(label) + 4
    for char in text:
        if used + _width(char) > room:
            lines.append(line)
            line, used = "    | ", 6
        line += char
        used += _width(char)
    return [*lines, line]


def card(proposal: PendingProposal, full: bool = False) -> list[str]:
    """A long payload that has a summary is left out unless asked for. The summary is the pack's
    code reading the same payload, not anyone's claim about it."""
    rows = "not stated" if proposal.affected_rows is None else proposal.affected_rows
    author = "written by the model, not checked" if proposal.by_model else "written by Redoubt"
    lines = [
        f"Proposal {proposal.id}",
        *labelled("Kind", proposal.kind),
        f"  Rows it changes: {rows}",
        *labelled("From", proposal.source),
        *labelled("Proposed by", proposal.proposed_by),
        f"  Expires: {proposal.expires_at.astimezone():%Y-%m-%d %H:%M}",
        "  What would be applied:",
    ]
    for label, text in proposal.summary:
        lines += labelled(f"  {one_line(label)}", text)
    long = len(json.dumps(proposal.payload)) > LONG_PAYLOAD
    if proposal.summary and long and not full:
        lines.append("    (the exact payload is long: see it with `redoubt proposals --full`)")
    else:
        for name, value in proposal.payload.items():
            lines += labelled(f"  {one_line(name)}", value)
    return [*lines, *labelled(f"Reason ({author})", proposal.reason)]


def run_proposals(args: argparse.Namespace) -> int:
    return _with_errors(lambda: _show_pending(args.member, args.full, sys.stdout))


def _show_pending(member_name: str | None, full: bool, out: TextIO) -> int:
    with command_connection("proposals", trace_dir(), saves=False) as conn:
        kinds = installed_kinds()  # after connecting: a pack waits 10 seconds for a database
        member = find_member(conn, member_name)
        pending = list_pending(conn, kinds, member.id)
    for proposal in pending:
        print("\n".join(card(proposal, full)) + "\n", file=out)
    print(f"{len(pending)} waiting for a decision", file=out)
    return 0


def run_approve(args: argparse.Namespace) -> int:
    return _with_errors(lambda: _decide_all(approve, args, sys.stdout, sys.stderr))


def run_reject(args: argparse.Namespace) -> int:
    return _with_errors(lambda: _decide_all(reject, args, sys.stdout, sys.stderr))


def _decide_all(
    decide: Callable[..., Outcome], args: argparse.Namespace, out: TextIO, err: TextIO
) -> int:
    """Each id is its own transaction, so one that fails doesn't undo the others."""
    worst = 0
    # autocommit: psycopg otherwise opens a transaction on the first query, and a decision needs
    # to own its transaction from start to finish.
    with command_connection(args.command, trace_dir()) as conn:
        kinds = installed_kinds()
        member = find_member(conn, args.member)
        for position, proposal_id in enumerate(args.ids):
            try:
                outcome = decide(conn, kinds, proposal_id, member.id, trace_dir(), args.note)
            except psycopg.OperationalError as error:
                if not is_lost(error):
                    raise
                # Lost while looking this one up. Later than that, `decide` returns an outcome. So
                # nothing here is in doubt: those before it are done, and the rest were not tried.
                record_failure(trace_dir(), args.command, LOST)
                print(f"error: {LOST}", file=err)
                _not_tried(args.ids[position:], err)
                return 1
            line = f"{proposal_id}: {_message(outcome.message)}"
            if outcome.status in ("done", "already"):
                rows = f" ({outcome.changes} rows changed)" if outcome.changes else ""
                print(f"{line}{rows}", file=out)
            else:
                print(f"error: {line}", file=err)
                worst = 1
            if conn.closed:
                _not_tried(args.ids[position + 1 :], err)
                break
    return worst


def _not_tried(ids: list[UUID], err: TextIO) -> None:
    for skipped in ids:
        print(f"error: {skipped}: not tried", file=err)


def _message(text: str) -> str:
    """An error can quote data, so no line breaks and no padding that wraps into a fake line."""
    return " ".join(one_line(text).split())


def _with_errors(action: Callable[[], int]) -> int:
    try:
        return action()
    except (MemberError, RegistryError, SettingsError, psycopg.Error) as error:
        print(f"error: {_message(str(error))}", file=sys.stderr)
    except TraceError as error:
        print(
            f"error: cannot write the trace under {trace_dir()}: {error.strerror}."
            " The proposal it was for is unchanged.",
            file=sys.stderr,
        )
    return 1
