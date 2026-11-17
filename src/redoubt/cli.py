"""The `redoubt` command line entry point."""

import argparse
import sys
from collections.abc import Callable
from importlib.metadata import entry_points

import psycopg

from redoubt import ask, trace_view
from redoubt.db.audit import AuditError, audit_database
from redoubt.db.bootstrap import BootstrapError, bootstrap
from redoubt.db.migrate import MigrationError, run_migrations
from redoubt.db.packs import discover_packs
from redoubt.db.settings import SettingsError, load_settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="redoubt", description="Local agent harness.")
    parser.add_argument("--version", action="version", version="redoubt 0.1.0")
    commands = parser.add_subparsers(dest="command", title="commands")

    db = commands.add_parser("db", help="set up the database")
    db_commands = db.add_subparsers(dest="db_command", required=True)
    db_commands.add_parser("bootstrap", help="create roles and the database (needs the superuser)")
    db_commands.add_parser(
        "migrate", help="apply new migrations and audit the result (runs as redoubt_owner)"
    )
    db_commands.add_parser("setup", help="bootstrap, then migrate: a fresh database in one command")

    ask.configure(commands.add_parser("ask", help="ask one question; prints the number, SQL, rows"))
    trace_view.configure(commands.add_parser("trace", help="show one run's trace as plain text"))

    # The harness may not import a pack, so packs add commands through installed entry points.
    # A pack command named like a built-in one makes argparse raise, rather than silently win.
    for command in entry_points(group="redoubt.commands"):
        command.load()(commands.add_parser(command.name))
    return parser


def run_db_command(command: str) -> int:
    try:
        settings = load_settings()
        packs = discover_packs()
        changes: list[str] = []
        if command in ("bootstrap", "setup"):
            changes += bootstrap(settings, packs)
        if command in ("migrate", "setup"):
            changes += [f"applied {name}" for name in run_migrations(settings, packs)]
            audit_database(settings, packs)
    except (AuditError, BootstrapError, MigrationError, SettingsError, psycopg.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for change in changes:
        print(change)
    print(f"{settings.database}: {len(changes)} change(s)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "db":
        return run_db_command(args.db_command)
    handler: Callable[[argparse.Namespace], int] | None = getattr(args, "handler", None)
    if handler is not None:
        return handler(args)
    parser.print_help()
    return 0
