"""`redoubt ask` and `redoubt trace`: one question in, the database's answer and a trace out.

What the person sees comes from the tool's rows, not from the model's prose, which is shown
second and labelled as the model's words. Everything printed goes through strip_controls (rule 10
in CLAUDE.md), because merchant names and model text can carry terminal escape codes.

Week 1 has no identity: every run is an owner with placeholder ids, and the authorizer allows
read tools only. Capability tokens replace it in week 2.
"""

import os
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO
from uuid import UUID, uuid4

from redoubt.agents import AgentSpec, AnyTool, PackSpec, Registry, RegistryError
from redoubt.db.packs import PackDb
from redoubt.injection import strip_controls
from redoubt.loop import Decision, RunResult, run_agent
from redoubt.providers.base import ModelProvider
from redoubt.tools import Table, ToolContext
from redoubt.trace import TraceEvent, TraceWriter, read_trace, trace_path

DEFAULT_TRACE_DIR = Path.home() / ".redoubt" / "traces"
MAX_ROWS_SHOWN = 20
# Placeholders until identity lands (week 2). Fixed values, so traces from week 1 are easy to spot.
WEEK1_SESSION = UUID(int=1)
WEEK1_MEMBERSHIP = UUID(int=2)


def trace_dir() -> Path:
    return Path(os.environ.get("REDOUBT_TRACE_DIR", DEFAULT_TRACE_DIR))


def allow_reads_only(tool: AnyTool, context: ToolContext) -> Decision:
    """The week-1 stand-in for capability tokens: read tools yes, anything else no."""
    if tool.effect == "read" and context.role in tool.roles:
        return Decision(True, "week-1 stand-in: read tools only")
    return Decision(False, f"week-1 stand-in: {tool.effect} tools are not allowed")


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
) -> tuple[RunResult, Path]:
    run_id = uuid4()
    path = trace_path(root, run_id, now().date())
    tools = {tool.name: tool for tool in pack.tools if tool.name in agent.tools}
    context = ToolContext(
        run_id=run_id,
        session_id=WEEK1_SESSION,
        membership_id=WEEK1_MEMBERSHIP,
        role="owner",
        agent=agent.name,
        pack=agent.pack,
    )
    with TraceWriter(path, run_id) as trace:
        result = run_agent(agent, tools, provider, question, context, trace, allow_reads_only)
    return result, path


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


def report(result: RunResult, path: Path, out: TextIO, err: TextIO) -> int:
    """Print the outcome. Exit 0 only when the run answered and its last tool call returned rows.

    An answer with no data behind it, or one given after the last query failed, is not an answer
    about money: the rows shown would not be the ones the model's words rest on. Every successful
    table is shown, in order, so a question answered with two queries shows both.
    """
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

    if last is not None and last.error is not None:
        reason = f"the last query failed: {last.error}"
    elif result.stop_reason == "answered":
        reason = "the model answered without a database result, so there is no answer to show"
    else:
        reason = result.error or result.stop_reason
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


def format_event(event: TraceEvent) -> str:
    """One line per event: sequence, time, type, then its fields. Plain text only."""
    fields = event.model_dump(exclude={"v", "run_id", "seq", "ts", "type"}, exclude_none=True)
    parts = [f"{name}={value}" for name, value in fields.items() if value not in ("", [], {})]
    return one_line(f"{event.seq:>3} {event.ts:%H:%M:%S} {event.type:<16} {' '.join(parts)}")


def show_trace(root: Path, run_id: str, out: TextIO = sys.stdout, err: TextIO = sys.stderr) -> int:
    path = find_trace(root, run_id)
    if path is None:
        print(f"error: no trace for run {one_line(run_id)} under {root}", file=err)
        return 1
    try:
        events = read_trace(path)
    except (OSError, ValueError) as error:
        print(f"error: {path} is not a valid trace: {type(error).__name__}", file=err)
        return 1
    for event in events:
        print(format_event(event), file=out)
    if not events or events[-1].type != "run_end":
        print("(no run_end: the run did not finish writing its trace)", file=out)
    return 0
