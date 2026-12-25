"""`redoubt ask` and `redoubt trace`: one question in, the database's answer and a trace out.

What the person sees comes from the tool's rows, not from the model's prose, which is shown
second and labelled as the model's words. Everything printed goes through strip_controls (rule 10
in CLAUDE.md), because merchant names and model text can carry terminal escape codes.

Every run belongs to a member and a session. A model's run also holds capability tokens
(`access.py`); a reading needs none, because no model chooses what it runs.
"""

import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO
from uuid import UUID, uuid4

import redoubt
from redoubt.access import RunAccess
from redoubt.agents import AgentSpec, PackSpec, Registry, RegistryError
from redoubt.db.packs import PackDb
from redoubt.injection import strip_controls
from redoubt.loop import Limits, RunResult, run_agent
from redoubt.members import Member
from redoubt.memory import notes_for
from redoubt.providers.base import ModelProvider
from redoubt.reading import (
    CorrectionError,
    Reader,
    Reading,
    ReadingUnavailable,
    parse_corrections,
)
from redoubt.routing import Router
from redoubt.sessions import Connection, Surface, open_session
from redoubt.tools import Role, Table, ToolContext, ToolError, ToolResult
from redoubt.trace import (
    Blocked,
    ErrorEvent,
    ProposalEvent,
    ReadingEvent,
    RouteEvent,
    RunEnd,
    RunStart,
    ToolCallEvent,
    ToolResultEvent,
    TraceEvent,
    TraceWriter,
    read_trace,
    trace_path,
)

DEFAULT_TRACE_DIR = Path.home() / ".redoubt" / "traces"
MAX_ROWS_SHOWN = 20
# For work with no member to name: the first import, before anyone exists, and jobs, which have no
# session. Questions used these too before #76, so old traces hold them.
WEEK1_SESSION = UUID(int=1)
WEEK1_MEMBERSHIP = UUID(int=2)


@dataclass(frozen=True)
class Caller:
    """Who asked, from where, and in which session. The role is what the database said just now."""

    membership_id: UUID
    role: Role
    surface: Surface
    session_id: UUID


def identify(conn: Connection, member: Member, surface: Surface) -> Caller:
    """This member, in their open session. Raises SessionError."""
    return Caller(member.id, member.role, surface, open_session(conn, member.id, surface))


def trace_dir() -> Path:
    return Path(os.environ.get("REDOUBT_TRACE_DIR", DEFAULT_TRACE_DIR))


def choose_agent(packs: Sequence[PackDb], agent_name: str | None) -> tuple[AgentSpec, PackSpec]:
    """Build every pack that has tools, and pick the agent: the named one, or the first pack's
    first agent. Raises RegistryError for an unknown name or when no pack has an agent."""
    registry = Registry()
    built: list[PackSpec] = []
    for pack in packs:
        if pack.build is not None:
            spec = pack.build()
            registry.add_pack(spec)
            built.append(spec)
    if agent_name is not None:
        agent = registry.agent(agent_name)
        return agent, registry.pack(agent.pack)
    for spec in built:
        if spec.agents:
            return spec.agents[0], spec
    raise RegistryError("no installed pack declares an agent")


def run_question(
    question: str,
    agent: AgentSpec,
    pack: PackSpec,
    provider: ModelProvider,
    root: Path,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    *,
    conn: Connection,
    caller: Caller,
    master_key: bytes,
    api: ModelProvider | None = None,
    use_api: bool = False,
    data: dict[str, Any] | None = None,
    eval_mode: bool = False,
    limits: Limits | None = None,
) -> tuple[RunResult, Path]:
    """Let the agent's model answer, as this member. `conn` is for tokens and proposals. The
    model's SQL never runs on it. `provider` is the local model. `api` is the cloud one, and
    is used only if `use_api` says the person asked and the router finds that it may be.
    `data` makes it a job: see run_agent. `limits` is for a job that nobody waits on: without it,
    the run gets the usual ones."""
    run_id = uuid4()
    path = trace_path(root, run_id, now().date())
    tools = {tool.name: tool for tool in pack.tools if tool.name in agent.tools}
    context = ToolContext(
        run_id=run_id,
        session_id=caller.session_id,
        membership_id=caller.membership_id,
        role=caller.role,
        agent=agent.name,
        pack=agent.pack,
    )
    kinds = {kind.name: kind for kind in pack.proposal_kinds}
    # Before the trace starts: a run that can't read its notes says so, and doesn't guess.
    memory = notes_for(conn, caller.membership_id, agent)
    with TraceWriter(path, run_id) as trace:
        access = RunAccess(conn, master_key, kinds, context, tools, trace)
        router = Router(conn, agent, context, trace, provider, api, use_api=use_api)
        result = run_agent(
            agent,
            tools,
            provider,
            question,
            context,
            trace,
            access.authorize,
            surface=caller.surface,
            router=router,
            memory=memory,
            data=data,
            eval_mode=eval_mode,
            limits=limits,
            begin=lambda: access.begin(path),
            store=access.store,
            end=access.end,
        )
    return result, path


READING_CALL_ID = "reading"


class _NoReading(Exception):
    """Internal: nothing was read (a refused correction or an error), so nothing runs."""


@dataclass
class ReadingResult:
    """One question answered (or declined) from a reading, with no model involved."""

    run_id: UUID
    reading: Reading | None  # None when a correction was refused before anything was read
    corrections: dict[str, str]
    result: ToolResult | None = None
    error: str | None = None  # a refused correction, a failed query, or an internal error
    refused: bool = False


def run_reading(
    question: str,
    agent: AgentSpec,
    reader: Reader,
    pairs: Sequence[str],
    root: Path,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    *,
    caller: Caller,
    corrects: UUID | None = None,
    eval_mode: bool = False,
) -> tuple[ReadingResult, Path]:
    """Read the question, then run the SQL built from the reading, as the pack's read role.

    `pairs` are the person's corrections as typed, "field=value". Every decision is traced: a
    refused correction (a block), the reading, the query, and the decline or the answer.
    `corrects` is the run being asked again; the caller has checked that this member may see it.
    """
    run_id = uuid4()
    path = trace_path(root, run_id, now().date())
    outcome = ReadingResult(run_id, None, {})
    started = time.monotonic()
    stop = "error"
    with TraceWriter(path, run_id) as trace:
        try:
            trace.emit(
                RunStart,
                session_id=caller.session_id,
                membership_id=caller.membership_id,
                role=caller.role,
                surface=caller.surface,
                agent=agent.name,
                pack=agent.pack,
                user_input=question,
                harness_version=redoubt.__version__,
                eval_mode=eval_mode,
                corrects=corrects,
            )
            trace.emit(RouteEvent, route="rules", provider="reader", reason="agent has a reader")
            try:
                corrections = parse_corrections(pairs, reader.fields())
                outcome.corrections = corrections
                reading = reader.read(question, corrections)
            except CorrectionError as error:
                outcome.error, outcome.refused, stop = str(error), True, "refused"
                trace.emit(Blocked, what="correction", detail=f"{list(pairs)}: {error}")
                reading = None
            except ReadingUnavailable as error:
                outcome.error, reading = str(error), None
                trace.emit(ErrorEvent, where="reading", message=str(error), recoverable=True)
            outcome.reading = reading
        except Exception as exc:  # end the run with a record, as the agent loop does
            outcome.error = f"internal error: {type(exc).__name__}"
            trace.emit(ErrorEvent, where="reading", message=repr(exc), recoverable=False)
            reading = None
        try:
            if reading is None:
                raise _NoReading
            trace.emit(
                ReadingEvent,
                fields={f.name: f.value for f in reading.fields},
                sources={f.name: f.source for f in reading.fields},
                corrections=outcome.corrections,
                sql=reading.sql,
                missing=list(reading.missing),
            )
            if reading.sql is not None:
                _run_reading_sql(reader, reading.sql, trace, outcome)
            stop = "declined" if reading.sql is None else ("error" if outcome.error else "answered")
        except _NoReading:
            pass
        except Exception as exc:  # end the run with a record, as the agent loop does
            outcome.result, stop = None, "error"
            outcome.error = f"internal error: {type(exc).__name__}"
            trace.emit(ErrorEvent, where="reading", message=repr(exc), recoverable=False)
        trace.emit(
            RunEnd,
            stop_reason=stop,
            error=outcome.error,
            answer=None,
            steps=0,
            tool_calls=1 if reading is not None and reading.sql is not None else 0,
            tokens_in=0,
            tokens_out=0,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
    return outcome, path


def _run_reading_sql(reader: Reader, sql: str, trace: TraceWriter, outcome: ReadingResult) -> None:
    outcome.result, outcome.error = run_traced(reader.run, sql, trace, READING_CALL_ID)


def run_traced(
    run: Callable[[str], ToolResult], sql: str, trace: TraceWriter, call_id: str
) -> tuple[ToolResult | None, str | None]:
    """Run a reading's SQL and record it: the result, or why there is none."""
    trace.emit(ToolCallEvent, call_id=call_id, tool="reading_sql", arguments=sql, effect="read")
    started = time.monotonic()
    try:
        result = run(sql)
    except ToolError as error:
        if error.blocked is not None:
            trace.emit(Blocked, what=error.blocked, detail=f"reading_sql: {error}")
        if error.outage:
            trace.emit(ErrorEvent, where="reading_sql", message=str(error), recoverable=True)
        trace.emit(
            ToolResultEvent,
            call_id=call_id,
            ok=False,
            error=str(error),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        return None, str(error)
    trace.emit(
        ToolResultEvent,
        call_id=call_id,
        ok=True,
        summary=result.summary,
        row_count=result.row_count,
        truncated=result.truncated,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return result, None


def _reading_lines(reading: Reading) -> list[str]:
    """Every field on its own line, assumed values marked, so the person can check each one."""
    width = max(len(f.name) for f in reading.fields)
    lines: list[str] = []
    for item in reading.fields:
        mark = {"default": "  (assumed)", "correction": "  (corrected)"}.get(item.source, "")
        lines.append(f"  {item.name.ljust(width)}  {one_line(item.value)}{mark}")
    return lines


def report_reading(
    outcome: ReadingResult, path: Path, fields: Mapping[str, str], out: TextIO, err: TextIO
) -> int:
    """Print the reading first, then the answer, or why there is none. Exit 0 only with rows."""
    if outcome.reading is None:
        print(f"error: {one_line(outcome.error or 'nothing was read')}", file=err)
        print(f"Fields: {', '.join(fields)}", file=err)
        print(f"Trace: {outcome.run_id} ({path})", file=err)
        return 1
    print("How the question was read (check every line):", file=out)
    for line in _reading_lines(outcome.reading):
        print(line, file=out)
    hint = "To correct it, ask again with --set field=value, for example --set kind=count."
    if outcome.reading.sql is None:
        print("\nNot answered. The reading is not complete:", file=out)
        for why in outcome.reading.missing:
            print(f"  {one_line(why)}", file=out)
        print(f"\n{hint}\nFields: {', '.join(fields)}", file=out)
        print(
            "If the reading above is what you meant, confirm it by setting any field to the value"
            " shown, for example --set kind=total.",
            file=out,
        )
        print(f"Trace: {outcome.run_id}", file=out)
        return 2
    if outcome.result is None or outcome.result.table is None:
        print(f"error: {one_line(outcome.error or 'no result')}", file=err)
        print(f"Trace: {outcome.run_id} ({path})", file=err)
        return 1
    print("\nAnswer, from the database:", file=out)
    table = outcome.result.table
    if len(table.rows) == 1 and all(value is None for value in table.rows[0]):
        print("  No matching rows: nothing in the data fits this reading.", file=out)
    else:
        for line in _table_lines(table):
            print(line, file=out)
    if outcome.result.truncated:
        print("  (cut short: a total over these rows may be incomplete)", file=out)
    print(f"SQL, built from the reading above:\n  {one_line(outcome.reading.sql)}", file=out)
    print(f"\n{hint}", file=out)
    print(f"Trace: {outcome.run_id}", file=out)
    return 0


def _table_lines(table: Table) -> list[str]:
    """The rows, every line indented, so nothing from the data or the SQL's column names can start
    a line at the margin, where the harness's own labels are."""
    if not table.rows:
        return ["  No rows."]
    if len(table.columns) == 1 and len(table.rows) == 1:
        return [f"  {_cell(table.rows[0][0])}"]
    lines = ["  " + " | ".join(one_line(name) for name in table.columns)]
    lines += ["  " + " | ".join(_cell(v) for v in row) for row in table.rows[:MAX_ROWS_SHOWN]]
    if len(table.rows) > MAX_ROWS_SHOWN:
        lines.append(f"  ... {len(table.rows) - MAX_ROWS_SHOWN} more rows not shown")
    return lines


def one_line(text: str) -> str:
    """strip_controls, then show line breaks and tabs as escapes. Data and model text must not be
    able to start a new line, or a merchant name could print a fake "Answer:" line."""
    cleaned = strip_controls(text)
    return (
        cleaned.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    )


def _cell(value: str | None) -> str:
    return "(none)" if value is None else one_line(value)


BUDGET_REACHED = (
    "the token budget is used up. A session's budget starts again after 30 minutes idle,"
    " a month's on the 1st. An owner can raise a cap with `redoubt budget --set local`."
)


def report(result: RunResult, path: Path, out: TextIO, err: TextIO) -> int:
    """Print the outcome. Exit 0 only when the run answered and its last tool call returned rows.

    An answer with no data behind it, or one given after the last query failed, is not an answer
    about money: the rows shown would not be the ones the model's words rest on. Every successful
    table is shown, in order, so a question answered with two queries shows both.
    """
    for notice in result.notices:
        print(f"Notice: {one_line(notice)}", file=out)
    if result.stop_reason == "awaiting_approval":
        for proposal in result.proposals:
            print(f"The agent proposes a change: {one_line(proposal.kind)}", file=out)
            print("Nothing is changed until a member who may decide approves it.", file=out)
            print("See it:     redoubt proposals", file=out)
            print(f"Approve it: redoubt approve {proposal.id}", file=out)
            print(f"Reject it:  redoubt reject {proposal.id}", file=out)
            print("With several members, add --as and your name to each.", file=out)
        print(f"\nTrace: {result.run_id}", file=out)
        return 0
    last = result.outcomes[-1] if result.outcomes else None
    if result.stop_reason == "answered" and last is not None and last.result is not None:
        tables = [o.result for o in result.outcomes if o.result is not None and o.result.table]
        for number, outcome in enumerate(tables, start=1):
            assert outcome.table is not None
            label = "Answer, from the database" if len(tables) == 1 else f"Result {number}"
            print(f"{label}:", file=out)
            for line in _table_lines(outcome.table):
                print(line, file=out)
            if outcome.truncated:
                print("  (cut short: a total over these rows may be incomplete)", file=out)
            print(f"SQL:\n  {one_line(outcome.summary)}\n", file=out)
        print(f"The model's summary (not checked):\n  {one_line(result.answer or '')}", file=out)
        print(f"\nTrace: {result.run_id}", file=out)
        return 0

    if result.stop_reason != "answered":  # why the run stopped, not an earlier failure
        reason = result.error or result.stop_reason
        if result.stop_reason == "budget_exhausted":
            reason = BUDGET_REACHED
    elif last is not None and last.error is not None:
        reason = f"the last tool call failed: {last.error}"
    else:
        reason = "the model answered without a database result, so there is no answer to show"
    print(f"error: {one_line(reason)}", file=err)
    print(f"Trace: {result.run_id} ({path})", file=err)
    return 1


def find_trace(root: Path, run_id: str) -> Path | None:
    """Trace files live under one folder per day. The id is checked first, so it can't be a path."""
    try:
        parsed = UUID(run_id)
    except ValueError:
        return None
    matches = sorted(root.glob(f"*/{parsed}.jsonl"))
    return matches[0] if matches else None


def find_decision_traces(root: Path, proposal_id: str) -> list[Path]:
    """Every attempt to approve or reject a proposal, oldest first. Each is its own file."""
    try:
        parsed = UUID(proposal_id)
    except ValueError:
        return []
    found = root.glob(f"*/approval-{parsed}-*.jsonl")
    return sorted(found, key=lambda path: (path.parent.name, path.stat().st_mtime_ns))


def format_event(event: TraceEvent) -> str:
    """One line per event: sequence, time, type, then its fields. Plain text only."""
    fields = event.model_dump(exclude={"v", "run_id", "seq", "ts", "type"}, exclude_none=True)
    parts = [f"{name}={value}" for name, value in fields.items() if value not in ("", [], {})]
    return one_line(f"{event.seq:>3} {event.ts:%H:%M:%S} {event.type:<16} {' '.join(parts)}")


def show_trace(root: Path, run_id: str, out: TextIO = sys.stdout, err: TextIO = sys.stderr) -> int:
    """A run's trace, then every decision on its proposals. A proposal's own id works too."""
    path = find_trace(root, run_id)
    decisions = find_decision_traces(root, run_id)
    if path is None and not decisions:
        print(f"error: no trace for run {one_line(run_id)} under {root}", file=err)
        return 1
    code = 0
    if path is not None:
        events = _print_trace(path, out, err)
        if events is None:
            code = 1
        else:
            for event in events:
                if isinstance(event, ProposalEvent):
                    decisions += find_decision_traces(root, str(event.proposal_id))
            if not events or events[-1].type != "run_end":
                print("(no run_end: the run did not finish writing its trace)", file=out)
    for decision in decisions:
        print("Decision on a proposal, made later:", file=out)
        # One damaged file, say from an attempt that was cut off, must not hide the others.
        if _print_trace(decision, out, err) is None:
            code = 1
    return code


def _print_trace(path: Path, out: TextIO, err: TextIO) -> list[TraceEvent] | None:
    try:
        events = read_trace(path)
    except (OSError, ValueError) as error:
        print(f"error: {path} is not a valid trace: {type(error).__name__}", file=err)
        return None
    for event in events:
        print(format_event(event), file=out)
    return events
