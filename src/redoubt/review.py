"""`redoubt proposals`, `approve` and `reject`: a person decides what gets written.

The card is part of the attack surface. A model may have written the reason, and a merchant name
may be in the payload. So every value is printed on one line after a label, with control characters
removed and line breaks shown as escapes, and a model's reason is labelled as one.
"""

import argparse
import json
import sys
from collections.abc import Callable
from typing import TextIO
from uuid import UUID

import psycopg

from redoubt.agents import Registry, RegistryError
from redoubt.approvals import Kinds, Outcome, PendingProposal, approve, list_pending, reject
from redoubt.ask import one_line, trace_dir
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.packs import discover_packs
from redoubt.db.settings import SettingsError, load_settings
from redoubt.members import MemberError, find_member

# `type` is evaluated only when used: at run time this argparse class can't take [...].
type Commands = argparse._SubParsersAction[argparse.ArgumentParser]  # pyright: ignore[reportPrivateUsage]


def add_review_commands(commands: Commands) -> None:
    listing = commands.add_parser("proposals", help="list the changes waiting for a decision")
    listing.set_defaults(handler=run_proposals)
    for name, text, handler in (
        ("approve", "apply proposed changes (owners only, for household data)", run_approve),
        ("reject", "close proposed changes without applying them", run_reject),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("ids", nargs="+", type=UUID, metavar="ID", help="a proposal's full id")
        command.add_argument("--note", help="why, kept with the decision")
        command.set_defaults(handler=handler)
        _add_member(command)
    _add_member(listing)


def _add_member(command: argparse.ArgumentParser) -> None:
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


def card(proposal: PendingProposal) -> list[str]:
    rows = "unknown" if proposal.affected_rows is None else str(proposal.affected_rows)
    author = "written by the model, not checked" if proposal.by_model else "written by Redoubt"
    lines = [
        f"Proposal {proposal.id}",
        f"  Kind: {one_line(proposal.kind)}",
        f"  Rows it changes: {rows}",
        f"  From: {one_line(proposal.source)}, for {one_line(proposal.proposed_by)}",
        f"  Expires: {proposal.expires_at.astimezone():%Y-%m-%d %H:%M}",
        "  What would be applied:",
    ]
    for name, value in proposal.payload.items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        lines.append(f"    {one_line(name)}: {one_line(text)}")
    lines.append(f"  Reason ({author}): {one_line(proposal.reason)}")
    return lines


def run_proposals(args: argparse.Namespace) -> int:
    return _with_errors(lambda: _show_pending(args.member, sys.stdout))


def _show_pending(member_name: str | None, out: TextIO) -> int:
    kinds = installed_kinds()
    with load_settings().connect(APP_ROLE, autocommit=True) as conn:
        member = find_member(conn, member_name)
        pending = list_pending(conn, kinds, member.id)
    for proposal in pending:
        print("\n".join(card(proposal)) + "\n", file=out)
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
    kinds = installed_kinds()
    worst = 0
    # autocommit: psycopg otherwise opens a transaction on the first query, and a decision needs
    # to own its transaction from start to finish.
    with load_settings().connect(APP_ROLE, autocommit=True) as conn:
        member = find_member(conn, args.member)
        for proposal_id in args.ids:
            outcome = decide(conn, kinds, proposal_id, member.id, trace_dir(), args.note)
            line = f"{proposal_id}: {one_line(outcome.message)}"
            if outcome.status in ("done", "already"):
                rows = f" ({outcome.changes} rows changed)" if outcome.changes else ""
                print(f"{line}{rows}", file=out)
            else:
                print(f"error: {line}", file=err)
                worst = 1
    return worst


def _with_errors(action: Callable[[], int]) -> int:
    try:
        return action()
    except (MemberError, RegistryError, SettingsError, psycopg.Error) as error:
        print(f"error: {one_line(str(error))}", file=sys.stderr)
    except OSError as error:
        print(
            f"error: cannot write the trace under {trace_dir()}: {error.strerror}."
            " The proposal it was for is unchanged.",
            file=sys.stderr,
        )
    return 1
