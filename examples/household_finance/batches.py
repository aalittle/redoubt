"""A job that asks the local model about a list, a few at a time (design section 4).

What the list holds, what is asked and what is done with an answer belong to the job. Here is what
every such job needs: only an owner may start one, each batch is a run of its own, two batches with
no answer stop it, and one trace says how it went.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import psycopg

import redoubt
from household_finance.categorize import CategorizeError, Connection, refused
from redoubt.approvals import ProposalError
from redoubt.ask import Caller, identify
from redoubt.db.errors import database_errors_traced
from redoubt.loop import RunResult
from redoubt.members import Member
from redoubt.sessions import Surface
from redoubt.trace import Notice, RunEnd, RunStart, TraceWriter, trace_path

# Says in the job's trace how many of a batch had a usable answer, and what was done with them.
type Note = Callable[[int, str], None]

# Called before each batch with how many were asked about, and how many there are. False stops the
# job, which keeps what it has.
type Watch = Callable[[int, int], bool]

BATCH = 10
STOPPED = "you stopped it"
MAX_FAILURES = 2  # batches; then the model is not doing the job, and more tries won't help


@dataclass
class ModelResult:
    job_id: UUID
    suggested: int = 0  # transactions
    unsure: int = 0  # stores the model had no usable answer for
    left: int = 0  # stores it was never asked about, or whose batch failed
    notices: list[str] = field(default_factory=lambda: [])
    stopped: str | None = None
    error: str | None = None  # why the last batch without an answer had none


def run_batches[T](
    conn: Connection,
    member: Member,
    root: Path,
    *,
    pack: str,
    agent: str,
    what: str,
    may_not: str,
    find: Callable[[Connection], Sequence[T]],
    ask: Callable[[Caller, Sequence[T]], RunResult],
    take: Callable[[ModelResult, Sequence[T], str, Note], None],
    finish: Callable[[ModelResult], None] = lambda _: None,
    surface: Surface = "cli",
    watch: Watch = lambda _asked, _all: True,
) -> ModelResult:
    """`ask` puts one batch to the model, and `take` gets the words it answered with. `take` must
    call its `Note` once, before it commits: what can't be traced must not be kept. `finish` runs
    once after the last batch, still as part of the job, so the job's trace says so if it fails.
    `may_not` is what a member who isn't an owner is told."""
    if member.role != "owner":
        raise refused(member, root, may_not)
    job = ModelResult(uuid4())
    started = datetime.now(UTC)
    items = find(conn)
    caller = identify(conn, member, surface)
    failures = 0
    with TraceWriter(trace_path(root, job.job_id, started.date()), job.job_id) as trace:
        trace.emit(
            RunStart,
            session_id=caller.session_id,
            membership_id=member.id,
            role=member.role,
            surface=surface,
            agent=agent,
            pack=pack,
            user_input=what,
            harness_version=redoubt.__version__,
            eval_mode=False,
            kind="job",
        )
        try:
            with database_errors_traced(trace, what):
                for start in range(0, len(items), BATCH):
                    if not watch(start, len(items)):
                        job.left += len(items) - start
                        job.stopped = STOPPED
                        trace.emit(Notice, text=f"{member.id} stopped it")
                        break
                    batch = items[start : start + BATCH]
                    result = ask(caller, batch)
                    job.notices += [n for n in result.notices if n not in job.notices]
                    if result.stop_reason != "answered":
                        failures += 1
                        job.left += len(batch)
                        job.error = result.error or result.stop_reason
                        trace.emit(Notice, text=f"batch {result.run_id}: no answer")
                        if result.rules_only or failures == MAX_FAILURES:
                            job.left += len(items) - start - len(batch)
                            job.stopped = job.error
                            break
                        continue
                    take(job, batch, result.answer or "", _note(trace, job, result, len(batch)))
                finish(job)
        except psycopg.Error:
            _end(trace, started, "error", "the database failed")
            raise
        except (CategorizeError, ProposalError) as error:
            _end(trace, started, "error", str(error))
            raise
        _end(trace, started, "error" if job.stopped else "suggested", job.stopped)
    return job


def _note(trace: TraceWriter, job: ModelResult, result: RunResult, size: int) -> Note:
    def note(answered: int, done: str) -> None:
        text = f"batch {result.run_id}: {answered} of {size} stores answered, {done}"
        trace.emit(Notice, text=text)
        job.unsure += size - answered

    return note


def _end(trace: TraceWriter, started: datetime, stop_reason: str, error: str | None) -> None:
    """The tokens are in each batch's own run."""
    trace.emit(
        RunEnd,
        stop_reason=stop_reason,
        error=error,
        answer=None,
        steps=0,
        tool_calls=0,
        tokens_in=0,
        tokens_out=0,
        latency_ms=int((datetime.now(UTC) - started).total_seconds() * 1000),
    )
