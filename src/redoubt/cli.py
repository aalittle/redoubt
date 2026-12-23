"""The `redoubt` command line entry point."""

import argparse
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from importlib.metadata import entry_points
from uuid import uuid4

import psycopg

from redoubt.agents import AgentSpec, RegistryError
from redoubt.api.command import configure as configure_web
from redoubt.ask import (
    Caller,
    choose_agent,
    identify,
    one_line,
    report,
    report_reading,
    run_question,
    run_reading,
    show_trace,
    trace_dir,
)
from redoubt.budget_command import add_budget_commands
from redoubt.db.audit import AuditError, audit_database
from redoubt.db.bootstrap import BootstrapError, bootstrap
from redoubt.db.command import command_connection, require_sound_database
from redoubt.db.migrate import MigrationError, run_migrations
from redoubt.db.packs import discover_packs
from redoubt.db.settings import SettingsError, load_settings
from redoubt.evals import configure_evals
from redoubt.injection import strip_controls
from redoubt.members import MemberError, find_member
from redoubt.memory_command import add_memory_commands
from redoubt.reading import Reader
from redoubt.review import add_member_option, add_review_commands
from redoubt.sessions import Connection, SessionError, end_sessions
from redoubt.signing import load_or_create_key
from redoubt.trace import Notice, TraceError, TraceWriter, trace_path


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
    ask.add_argument(
        "--route",
        choices=("local", "api"),
        help="which model writes the SQL. `api` sends the question to a cloud model: only for"
        " made-up data, and only after `redoubt cloud on`",
    )
    add_member_option(ask)
    session = commands.add_parser("session", help="end your session")
    session_commands = session.add_subparsers(dest="session_command", required=True)
    end = session_commands.add_parser(
        "end", help="end your open sessions, and revoke what agents may still do for you"
    )
    add_member_option(end)
    end.set_defaults(handler=run_session_end)
    trace = commands.add_parser("trace", help="show a run's trace as plain text")
    trace.add_argument("run_id")

    add_review_commands(commands)
    add_memory_commands(commands)
    add_budget_commands(commands)
    configure_web(commands.add_parser("web", help="open the web UI, on this machine only"))

    configure_evals(commands.add_parser("evals", help="measure the agents on made-up data"))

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
    question: str,
    agent_name: str | None,
    pairs: list[str],
    model_sql: bool = False,
    member_name: str | None = None,
    use_api: bool = False,
) -> int:
    try:
        # First of all, so that a database that is down is said once, and at once.
        with command_connection("ask", trace_dir(), saves=False) as conn:
            require_sound_database("ask", trace_dir(), discover_packs())
            caller = identify(conn, find_member(conn, member_name), "cli")
            return _ask(conn, caller, question, agent_name, pairs, model_sql or use_api, use_api)
    except AuditError as error:
        print(f"error: {strip_controls(str(error))}", file=sys.stderr)
        return 1
    except (MemberError, RegistryError, SessionError, SettingsError, psycopg.Error) as error:
        print(f"error: {one_line(str(error))}", file=sys.stderr)
        return 1


def _ask(
    conn: Connection,
    caller: Caller,
    question: str,
    agent_name: str | None,
    pairs: list[str],
    model_sql: bool,
    use_api: bool,
) -> int:
    agent, pack = choose_agent(discover_packs(), agent_name)
    if agent.mode != "chat":
        print(f"error: {agent.name} works on batches and answers no questions", file=sys.stderr)
        return 1
    if model_sql and pairs:
        print("error: --set corrects the reading; --model-sql skips it. Use one.", file=sys.stderr)
        return 1
    if agent.reader is not None and not model_sql:
        return _read(caller, question, agent, agent.reader, pairs)
    if pairs:
        print(f"error: agent {agent.name} has no reader to correct", file=sys.stderr)
        return 1
    if model_sql:
        print("The model writes this SQL itself. Nothing checks it against your question.")

    try:
        master_key = load_or_create_key()
    except (OSError, ValueError) as error:
        print(f"error: cannot use the signing key: {error}", file=sys.stderr)
        return 1

    # Imported here: the model provider pulls in a lot, and `redoubt db` should stay quick.
    from redoubt.providers.cohere_api import api_provider
    from redoubt.providers.mlx_local import MlxProvider

    try:
        result, path = run_question(
            question,
            agent,
            pack,
            MlxProvider(),
            trace_dir(),
            api=api_provider(load_settings().secrets) if use_api else None,
            use_api=use_api,
            conn=conn,
            caller=caller,
            master_key=master_key,
        )
    except OSError as error:  # the trace could not be created, so the run must not happen
        print(
            f"error: cannot write the trace under {trace_dir()}: {error.strerror}", file=sys.stderr
        )
        return 1
    code = report(result, path, sys.stdout, sys.stderr)
    if result.rules_only and agent.reader is not None:  # the last step down: no model at all
        print("Notice: No model can be used, so this answer is from fixed rules.\n")
        return _read(caller, question, agent, agent.reader, [])
    return code


def _read(caller: Caller, question: str, agent: AgentSpec, reader: Reader, pairs: list[str]) -> int:
    try:
        outcome, path = run_reading(question, agent, reader, pairs, trace_dir(), caller=caller)
    except OSError as error:
        print(
            f"error: cannot write the trace under {trace_dir()}: {error.strerror}", file=sys.stderr
        )
        return 1
    return report_reading(outcome, path, reader.fields(), sys.stdout, sys.stderr)


def run_session_end(args: argparse.Namespace) -> int:
    root = trace_dir()
    try:
        with command_connection("session", root) as conn:
            member = find_member(conn, args.member)
            trace_id = uuid4()
            path = trace_path(root, trace_id, datetime.now(UTC).date())
            with TraceWriter(path, trace_id) as trace, conn.transaction():
                sessions, tokens = end_sessions(conn, member.id)
                text = f"ended {sessions} session(s) and revoked {tokens} token(s)"
                trace.emit(Notice, text=f"{member.id} {text}")
    except (MemberError, SettingsError, TraceError, psycopg.Error) as error:
        print(f"error: {one_line(str(error))}", file=sys.stderr)
        return 1
    print(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "db":
        return run_db_command(args.db_command)
    if args.command == "ask":
        return run_ask_command(
            args.question,
            args.agent,
            args.corrections,
            args.model_sql or args.route is not None,
            args.member,
            args.route == "api",
        )
    if args.command == "trace":
        return show_trace(trace_dir(), args.run_id, sys.stdout, sys.stderr)
    handler: Callable[[argparse.Namespace], int] | None = getattr(args, "handler", None)
    if handler is not None:
        return handler(args)
    parser.print_help()
    return 0
