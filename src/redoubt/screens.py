"""Opening a pack's screen: run its fixed questions, and let the pack draw the answers.

No text is read and no model runs. The pack states each reading, builds its SQL, and runs it as its
read role, the same way as for a typed question (`run_reading`). Everything goes in one trace.

A question that can't be answered never becomes a number. The pack is told there is no answer, and
the page is told why. See docs/adr/0028-packs-describe-screens.md.
"""

import time
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import redoubt
from redoubt.ask import Caller, run_traced
from redoubt.reading import ReadingUnavailable
from redoubt.surface import Finds, Heard, Hears, Question, Screen, screen_json
from redoubt.tools import ToolResult
from redoubt.trace import (
    ErrorEvent,
    ReadingEvent,
    RouteEvent,
    RunEnd,
    RunStart,
    TraceWriter,
    trace_path,
)


@dataclass
class _Run:
    """One opening, while it is being traced."""

    id: UUID
    trace: TraceWriter
    problem: str | None = "nothing was shown"
    declined: bool = False
    queries: int = 0


@contextmanager
def _traced(
    screen: Screen,
    pack: str,
    what: str,
    root: Path,
    now: datetime,
    caller: Caller,
    reason: str = "fixed questions",
) -> Generator[_Run]:
    """A trace with a start and an end. Whatever goes wrong inside is recorded, and `problem` then
    says so in words that quote no data."""
    started = time.monotonic()
    run_id = uuid4()
    with TraceWriter(trace_path(root, run_id, now.date()), run_id) as trace:
        run = _Run(run_id, trace)
        trace.emit(
            RunStart,
            session_id=caller.session_id,
            membership_id=caller.membership_id,
            role=caller.role,
            surface=caller.surface,
            agent=screen.name,
            pack=pack,
            user_input=what,
            harness_version=redoubt.__version__,
            eval_mode=False,
            kind="screen",
        )
        trace.emit(RouteEvent, route="rules", provider="screen", reason=reason)
        try:
            yield run
        except ReadingUnavailable as error:
            run.problem = str(error)
            trace.emit(ErrorEvent, where="screen", message=run.problem, recoverable=True)
        except Exception as error:  # end the run with a record, as the agent loop does
            run.problem = f"internal error: {type(error).__name__}"
            trace.emit(ErrorEvent, where="screen", message=repr(error), recoverable=False)
        trace.emit(
            RunEnd,
            stop_reason="error"
            if run.problem is not None
            else ("declined" if run.declined else "answered"),
            error=run.problem,
            answer=None,
            steps=0,
            tool_calls=run.queries,
            tokens_in=0,
            tokens_out=0,
            latency_ms=int((time.monotonic() - started) * 1000),
        )


def open_screen(
    screen: Screen,
    pack: str,
    root: Path,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    *,
    caller: Caller,
) -> dict[str, Any]:
    """What the browser shows, with each question's reading, SQL, and why it has no answer."""
    view: dict[str, Any] | None = None
    asked: Sequence[Question] = ()
    answers: dict[str, ToolResult | None] = {}
    errors: dict[str, str] = {}
    with _traced(screen, pack, screen.title, root, now(), caller) as run:
        asked = _apart(screen.questions())
        for question in asked:
            answers[question.id], error = _answer(screen, question, run)
            if error is not None:
                errors[question.id] = error
        drawn = screen.draw(answers)
        every = _apart([*asked, *drawn.behind])
        view = screen_json(drawn, every)
        asked = every
        run.problem = None
    return {
        "run_id": str(run.id),
        "title": screen.title,
        "error": run.problem,
        "view": view,
        "questions": [
            {
                "id": question.id,
                "label": question.label,
                "fields": [
                    {"name": f.name, "value": f.value, "source": f.source}
                    for f in question.reading.fields
                ],
                "sql": question.reading.sql,
                "error": errors.get(question.id),
            }
            for question in asked
        ],
    }


def open_rows(
    screen: Screen,
    pack: str,
    question_id: str,
    root: Path,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    *,
    caller: Caller,
) -> dict[str, Any] | None:
    """The rows behind one question's answer, or None if the screen has no such question."""
    question: Question | None = None
    result: ToolResult | None = None
    with _traced(screen, pack, f"{screen.title}: rows", root, now(), caller) as run:
        question = next((q for q in screen.questions() if q.id == question_id), None)
        if question is None and isinstance(screen, Finds):
            question = screen.find(question_id)
        if question is None:
            run.problem = "no such question"
        elif question.rows_sql is None:
            run.problem = "the rows behind this can't be listed"
        else:
            run.queries += 1
            result, run.problem = run_traced(screen.rows, question.rows_sql, run.trace, question.id)
    if question is None and run.problem == "no such question":
        return None
    table = None if result is None else result.table
    return {
        "run_id": str(run.id),
        "error": run.problem,
        "table": None
        if table is None
        else {"columns": list(table.columns), "rows": [list(row) for row in table.rows]},
        "truncated": result is not None and result.truncated,
        "action": None if question is None or question.action is None else asdict(question.action),
    }


def hear(
    screen: Hears,
    pack: str,
    text: str,
    root: Path,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    *,
    caller: Caller,
) -> dict[str, Any]:
    """The sentence that typed words fill in. It is not answered here: the page opens it like any
    other, which is a run of its own."""
    heard = Heard(None)
    reason = "typed words fill in a sentence"
    with _traced(screen, pack, text, root, now(), caller, reason) as run:
        heard = screen.hear(text)
        run.trace.emit(
            ReadingEvent,
            fields={"sentence": heard.said or "none"},
            sources={"sentence": "question"},
            corrections={},
            sql=None,
            missing=[heard.note] if heard.declined else [],
            call_id="sentence",
        )
        run.declined = heard.declined
        run.problem = None
    return {
        "run_id": str(run.id),
        "error": run.problem,
        "pick": heard.pick,
        "note": heard.note,
        "declined": heard.declined,
    }


def _apart(questions: Sequence[Question]) -> Sequence[Question]:
    if len({question.id for question in questions}) != len(questions):
        raise ValueError("two questions of a screen have the same id")
    return questions


def _answer(screen: Screen, question: Question, run: _Run) -> tuple[ToolResult | None, str | None]:
    reading = question.reading
    run.trace.emit(
        ReadingEvent,
        fields={f.name: f.value for f in reading.fields},
        sources={f.name: f.source for f in reading.fields},
        corrections={},
        sql=reading.sql,
        missing=list(reading.missing),
        call_id=question.id,
    )
    if reading.sql is None:
        return None, "; ".join(reading.missing)
    run.queries += 1
    result, error = run_traced(screen.run, reading.sql, run.trace, question.id)
    if result is not None and result.truncated:
        # Some rows are missing, so a total worked out from them would be too low.
        return None, "there are too many rows to add up"
    return result, error
