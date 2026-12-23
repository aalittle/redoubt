"""`redoubt memory`: a member sees, adds, shares and erases what their agents may remember."""

import argparse
import sys
from uuid import UUID

import psycopg

from redoubt.agents import RegistryError
from redoubt.approvals import ProposalError
from redoubt.ask import choose_agent, one_line, trace_dir
from redoubt.db.command import command_connection
from redoubt.db.packs import discover_packs
from redoubt.db.settings import SettingsError, load_settings
from redoubt.members import MemberError, find_member
from redoubt.memory import Entry, MemberMemory, MemoryUnavailable, erase_expired, memory_setup
from redoubt.review import Commands, add_member_option, installed_kinds
from redoubt.trace import TraceError


def add_memory_commands(commands: Commands) -> None:
    memory = commands.add_parser("memory", help="see and change what your agents remember")
    actions = memory.add_subparsers(dest="action", required=True)
    parsers = {
        name: actions.add_parser(name, help=text)
        for name, text in (
            ("list", "your notes, and those waiting for your approval"),
            ("add", "save a note; typing it is the approval"),
            ("delete", "erase a note's text for good"),
            ("share", "let all your agents use a note"),
            ("unshare", "keep a note for the one agent that reads its type"),
        )
    }
    parsers["add"].add_argument("type", help="such as preference, alias or decision")
    parsers["add"].add_argument("text")
    parsers["add"].add_argument(
        "--private", action="store_true", help="only for the agent that reads this type"
    )
    for name in ("delete", "share", "unshare"):
        parsers[name].add_argument("id", type=UUID, help="the note's full id")
    for parser in parsers.values():
        add_member_option(parser)
    memory.set_defaults(handler=run_memory)


def _lines(entry: Entry) -> list[str]:
    kept = "until deleted" if entry.expires_at is None else f"until {entry.expires_at:%Y-%m-%d}"
    used = "all your agents" if entry.agent is None else f"only {entry.agent}"
    waiting = "  WAITING for your approval, see `redoubt proposals`" * (entry.status == "pending")
    return [
        f"{entry.id}  {one_line(entry.type)}{waiting}",
        f"  {one_line(entry.text)}",
        f"  {one_line(used)}, kept {kept}",
    ]


def run_memory(args: argparse.Namespace) -> int:
    root = trace_dir()
    try:
        erase_expired(load_settings(), root)
        _, pack = choose_agent(discover_packs(), None)
        setup = memory_setup(pack)
        with command_connection("memory", root) as conn:
            memory = MemberMemory(conn, find_member(conn, args.member).id, root)
            if args.action == "list":
                entries = memory.list()
                for entry in entries:
                    print("\n".join(_lines(entry)))
                if not entries:
                    print("Nothing is remembered.")
            elif args.action == "add":
                agent = setup.agent_for(args.type, private=args.private)
                outcome = memory.add(installed_kinds(), args.type, args.text, agent)
                if outcome.status != "done":
                    print(f"error: {one_line(outcome.message)}", file=sys.stderr)
                    return 1
                print("Saved.")
            elif args.action == "delete":
                memory.delete(args.id)
                print("Erased.")
            elif args.action == "share":
                memory.share(args.id, setup.types)
                print("All your agents may use it now.")
            else:
                kind = next((e.type for e in memory.list() if e.id == args.id), "")
                memory.unshare(args.id, setup.agent_for(kind, private=True) or "")
                print("Only one agent may use it now.")
    except (
        MemberError,
        MemoryUnavailable,
        ProposalError,
        RegistryError,
        SettingsError,
        TraceError,
        psycopg.Error,
    ) as error:
        print(f"error: {one_line(str(error))}", file=sys.stderr)
        return 1
    return 0
