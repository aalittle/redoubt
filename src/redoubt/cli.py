"""The `redoubt` command line entry point."""

import argparse
import logging
import sys
from collections.abc import Callable
from importlib.metadata import entry_points

import psycopg

from redoubt.agents import RegistryError
from redoubt.ask import (
    choose_agent,
    report,
    report_reading,
    run_question,
    run_reading,
    show_trace,
    trace_dir,
)
from redoubt.db.audit import AuditError, audit_database
from redoubt.db.bootstrap import BootstrapError, bootstrap
from redoubt.db.migrate import MigrationError, run_migrations
from redoubt.db.packs import discover_packs
from redoubt.db.settings import SettingsError, load_settings
from redoubt.injection import strip_controls
from redoubt.reading import CorrectionError, parse_corrections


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

    ask = commands.add_parser("ask", help="ask a question; answers come from the database")
    ask.add_argument("question")
    ask.add_argument("--agent", help="which agent answers (default: the first pack's first)")
    ask.add_argument(
        "--set",
        dest="corrections",
        action="append",
        default=[],
        metavar="FIELD=VALUE",
        help="correct one field of the reading; repeat for more",
    )
    ask.add_argument(
        "--model-sql",
        action="store_true",
        help="let the model write the SQL instead of reading the question (unchecked)",
    )
    trace = commands.add_parser("trace", help="show a run's trace as plain text")
    trace.add_argument("run_id")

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


def run_ask_command(
    question: str, agent_name: str | None, pairs: list[str], model_sql: bool = False
) -> int:
    # The pool logs every failed reconnect. One clear error at the end says more than twelve.
    logging.getLogger("psycopg.pool").setLevel(logging.CRITICAL)

    try:
        agent, pack = choose_agent(discover_packs(), agent_name)
    except (RegistryError, SettingsError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if model_sql and pairs:
        print("error: --set corrects the reading; --model-sql skips it. Use one.", file=sys.stderr)
        return 1
    if agent.reader is not None and not model_sql:
        try:
            corrections = parse_corrections(pairs, agent.reader.fields())
            outcome, path = run_reading(question, agent, agent.reader, corrections, trace_dir())
        except CorrectionError as error:
            print(f"error: {strip_controls(str(error))}", file=sys.stderr)
            return 1
        except OSError as error:
            print(
                f"error: cannot write the trace under {trace_dir()}: {error.strerror}",
                file=sys.stderr,
            )
            return 1
        return report_reading(outcome, path, agent.reader.fields(), sys.stdout, sys.stderr)
    if pairs:
        print(f"error: agent {agent.name} has no reader to correct", file=sys.stderr)
        return 1
    if model_sql:
        print("The model writes this SQL itself. Nothing checks it against your question.")

    # Imported here: the model provider pulls in a lot, and `redoubt db` should stay quick.
    from redoubt.providers.mlx_local import MlxProvider

    try:
        result, path = run_question(question, agent, pack, MlxProvider(), trace_dir())
    except OSError as error:  # the trace could not be created, so the run must not happen
        print(
            f"error: cannot write the trace under {trace_dir()}: {error.strerror}", file=sys.stderr
        )
        return 1
    return report(result, path, sys.stdout, sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "db":
        return run_db_command(args.db_command)
    if args.command == "ask":
        return run_ask_command(args.question, args.agent, args.corrections, args.model_sql)
    if args.command == "trace":
        return show_trace(trace_dir(), args.run_id)
    handler: Callable[[argparse.Namespace], int] | None = getattr(args, "handler", None)
    if handler is not None:
        return handler(args)
    parser.print_help()
    return 0
