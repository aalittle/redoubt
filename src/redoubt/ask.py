"""`redoubt ask`: one question, one agent run, and the number, SQL and rows that answer it.

The order is fixed: the run id and trace file first, then a database check, then the model. So a
stopped Postgres costs no model load and still leaves a trace (technical-design.md section 11).

The number printed comes from the last successful query, never from the model's prose: a model
can say anything, and the query result is what the person can check against the SQL and rows.
"""

import argparse
import contextlib
import os
import sys
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TextIO
from uuid import UUID, uuid4

import psycopg

import redoubt
from redoubt.agents import AgentSpec, AnyTool, Registry, RegistryError
from redoubt.db.packs import PackDb, PackRuntime, discover_pack_runtimes
from redoubt.db.settings import DbSettings, SettingsError, load_settings
from redoubt.injection import strip_controls
from redoubt.loop import Decision, run_agent
from redoubt.providers.base import ModelProvider, ProviderError
from redoubt.query_isolation import QueryResult, open_read_pool, run_generated_sql
from redoubt.tools import ToolContext
from redoubt.trace import ErrorEvent, RunEnd, RunStart, TraceWriter, trace_path

CONNECT_TIMEOUT_SECONDS = 3
ROWS_SHOWN = 500
# Week 1 has no identity yet (week 2 adds --as and capability tokens), so every run is this
# placeholder owner. The all-zero UUID can never be a real membership's id.
LOCAL_OWNER = UUID(int=0)
WEEK1_REASON = "week1: read tools only, no capability tokens"

type RunQuery = Callable[[str], QueryResult]
type ConnectQueries = Callable[[DbSettings, PackDb], AbstractContextManager[RunQuery]]


class DatabaseUnreachable(Exception):
    """The read role could not connect. The message is the one a person sees."""


def unreachable_message(settings: DbSettings) -> str:
    where = f"{settings.host}:{settings.port}"
    return f"Database not reachable at {where}. Is `docker compose up` running?"


@contextlib.contextmanager
def connect_read_queries(settings: DbSettings, pack: PackDb) -> Generator[RunQuery]:
    """Check the read role can log in, then yield the query isolation path bound to it.

    The check is one plain connection with a short timeout, so a stopped server fails in seconds,
    once, with no retry (rule 9 in CLAUDE.md).
    """
    password = settings.password_for(pack.read_role)
    try:
        psycopg.connect(
            host=settings.host,
            port=settings.port,
            dbname=settings.database,
            user=pack.read_role,
            password=password,
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
        ).close()
    except psycopg.OperationalError:
        raise DatabaseUnreachable(unreachable_message(settings)) from None
    pool = open_read_pool(settings, pack.read_role)
    try:
        yield lambda sql: run_generated_sql(pool, pack.read_role, sql)
    finally:
        pool.close()


def load_model() -> ModelProvider:
    """The local model. Imported here so tests and Linux never touch MLX."""
    from redoubt.providers.mlx_local import MlxLocalProvider

    return MlxLocalProvider()


def read_only(tool: AnyTool, context: ToolContext) -> Decision:
    """Week 1's authorizer: read tools only, until capability tokens exist."""
    return Decision(allowed=tool.effect == "read", reason=WEEK1_REASON)


@dataclass
class _Queries:
    """The run_query the pack gets. Records each successful query, for display after the run."""

    runner: RunQuery | None = None
    done: list[tuple[str, QueryResult]] = field(default_factory=lambda: [])

    def __call__(self, sql: str) -> QueryResult:
        assert self.runner is not None, "the database is connected before the run starts"
        result = self.runner(sql)
        self.done.append((sql, result))
        return result


def trace_root() -> Path:
    return Path(os.environ.get("REDOUBT_TRACE_DIR", "traces"))


def _pick_agent(registry: Registry, agents: list[AgentSpec], name: str | None) -> AgentSpec:
    if name is not None:
        return registry.agent(name)
    chat = [agent for agent in agents if agent.mode == "chat"]
    if len(chat) != 1:
        names = ", ".join(sorted(agent.name for agent in chat)) or "none"
        raise RegistryError(f"choose an agent with --agent ({names})")
    return chat[0]


def _fail_before_run(
    trace: TraceWriter,
    context: ToolContext,
    question: str,
    where: str,
    message: str,
) -> None:
    """The run never reached the loop, so write its whole record here."""
    trace.emit(
        RunStart,
        session_id=context.session_id,
        membership_id=context.membership_id,
        role=context.role,
        surface="cli",
        agent=context.agent,
        pack=context.pack,
        user_input=question,
        harness_version=redoubt.__version__,
        eval_mode=False,
    )
    trace.emit(ErrorEvent, where=where, message=message, recoverable=False)
    trace.emit(
        RunEnd,
        stop_reason="error",
        error=message,
        answer=None,
        steps=0,
        tool_calls=0,
        tokens_in=0,
        tokens_out=0,
        latency_ms=0,
    )


def _number(result: QueryResult) -> str | None:
    """The value of a 1-row, 1-column result, if it is a finite decimal. Otherwise None."""
    if len(result.columns) != 1 or len(result.rows) != 1:
        return None
    value = result.rows[0][0]
    if value is None:
        return None
    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        return None
    return value.strip() if number.is_finite() else None


def _show(text: str, out: TextIO) -> None:
    print(strip_controls(text), file=out)


def _print_result(sql: str, result: QueryResult, out: TextIO) -> None:
    number = _number(result)
    if number is not None:
        _show(f"answer: {number}", out)
    _show("sql:", out)
    for line in sql.strip().splitlines():
        _show(f"  {line}", out)
    shown = result.rows[:ROWS_SHOWN]
    _show(f"rows ({len(result.rows)}):", out)
    _show(" | ".join(column.name for column in result.columns), out)
    for row in shown:
        _show(" | ".join("NULL" if value is None else value for value in row), out)
    if result.truncated or len(result.rows) > ROWS_SHOWN:
        _show("(more rows than shown, or values cut: the result was limited)", out)


def run_ask(
    question: str,
    *,
    settings: DbSettings,
    trace_root: Path,
    today: date,
    provider_factory: Callable[[], ModelProvider],
    connect_queries: ConnectQueries = connect_read_queries,
    out: TextIO,
    err: TextIO,
    agent_name: str | None = None,
) -> int:
    """Run one question. Returns the exit code: 0 only if the run answered and a query ran."""
    queries = _Queries()
    runtime = PackRuntime(run_query=queries, today=today)
    registry = Registry()
    agents: list[AgentSpec] = []
    pack_dbs: dict[str, PackDb] = {}
    try:
        for pack_db, factory in discover_pack_runtimes():
            spec = factory(runtime)
            registry.add_pack(spec)
            agents.extend(spec.agents)
            pack_dbs[spec.name] = pack_db
        agent = _pick_agent(registry, agents, agent_name)
    except (RegistryError, TypeError) as error:
        _show(f"error: {error}", err)
        return 1

    run_id = uuid4()
    context = ToolContext(
        run_id=run_id,
        session_id=LOCAL_OWNER,
        membership_id=LOCAL_OWNER,
        role="owner",
        agent=agent.name,
        pack=agent.pack,
    )
    with TraceWriter(trace_path(trace_root, run_id, today), run_id) as trace:
        _show(f"run: {run_id}", out)
        with contextlib.ExitStack() as stack:
            try:
                queries.runner = stack.enter_context(
                    connect_queries(settings, pack_dbs[agent.pack])
                )
            except DatabaseUnreachable as error:
                _fail_before_run(trace, context, question, "database", str(error))
                _show(str(error), err)
                return 1
            except SettingsError as error:
                _fail_before_run(trace, context, question, "database", str(error))
                _show(f"error: {error}", err)
                return 1
            try:
                provider = provider_factory()
            except ProviderError as error:
                message = f"Local model unavailable: {error}"
                _fail_before_run(trace, context, question, "provider", message)
                _show(message, err)
                return 1
            result = run_agent(
                agent,
                registry.tools_for(agent),
                provider,
                question,
                context,
                trace,
                read_only,
                route_reason="local only (week 1)",
            )

    if result.stop_reason != "answered":
        _show(f"error: {result.error or result.stop_reason}", err)
    if not queries.done:
        if result.stop_reason == "answered":
            _show("error: the model answered without running a query, so there is no number", err)
        return 1
    _print_result(*queries.done[-1], out)
    return 0 if result.stop_reason == "answered" else 1


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("question", help="a question about the data, in quotes")
    parser.add_argument("--agent", help="which agent answers (default: the only chat agent)")
    parser.set_defaults(handler=handle)


def handle(args: argparse.Namespace) -> int:
    try:
        settings = load_settings()
    except (SettingsError, ValueError) as error:
        _show(f"error: {error}", sys.stderr)
        return 1
    return run_ask(
        args.question,
        settings=settings,
        trace_root=trace_root(),
        today=date.today(),
        provider_factory=lambda: load_model(),  # looked up per call, so tests can replace it
        out=sys.stdout,
        err=sys.stderr,
        agent_name=args.agent,
    )
