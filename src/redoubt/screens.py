"""Opening a pack's screen: run its fixed questions, and let the pack draw the answers.

No text is read and no model runs. The pack states each reading, builds its SQL, and runs it as its
read role, the same way as for a typed question (`run_reading`). Everything goes in one trace.

A question that can't be answered never becomes a number. The pack is told there is no answer, and
the page is told why. See docs/adr/0028-packs-describe-screens.md.
"""

import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import redoubt
from redoubt.ask import Caller, run_traced
from redoubt.reading import ReadingUnavailable
from redoubt.surface import Question, Screen, screen_json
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


def open_screen(
    screen: Screen,
    pack: str,
    root: Path,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    *,
    caller: Caller,
) -> dict[str, Any]:
    """What the browser shows, with each question's reading, SQL, and why it has no answer."""
    run_id = uuid4()
    started = time.monotonic()
    view: dict[str, Any] | None = None
    asked: Sequence[Question] = ()
    answers: dict[str, ToolResult | None] = {}
    errors: dict[str, str] = {}
    problem: str | None = None
    with TraceWriter(trace_path(root, run_id, now().date()), run_id) as trace:
        trace.emit(
            RunStart,
            session_id=caller.session_id,
            membership_id=caller.membership_id,
            role=caller.role,
            surface=caller.surface,
            agent=screen.name,
            pack=pack,
            user_input=screen.title,
            harness_version=redoubt.__version__,
            eval_mode=False,
            kind="screen",
        )
        trace.emit(RouteEvent, route="rules", provider="screen", reason="fixed questions")
        try:
            asked = screen.questions()
            if len({question.id for question in asked}) != len(asked):
                raise ValueError("two questions of a screen have the same id")
            for question in asked:
                answers[question.id], error = _answer(screen, question, trace)
                if error is not None:
                    errors[question.id] = error
            view = screen_json(screen.draw(answers), asked)
        except ReadingUnavailable as error:
            problem = str(error)
            trace.emit(ErrorEvent, where="screen", message=problem, recoverable=True)
        except Exception as error:  # end the run with a record, as the agent loop does
            problem = f"internal error: {type(error).__name__}"
            trace.emit(ErrorEvent, where="screen", message=repr(error), recoverable=False)
        trace.emit(
            RunEnd,
            stop_reason="error" if view is None else "answered",
            error=problem,
            answer=None,
            steps=0,
            tool_calls=sum(q.reading.sql is not None for q in asked if q.id in answers),
            tokens_in=0,
            tokens_out=0,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
    return {
        "run_id": str(run_id),
        "title": screen.title,
        "error": problem,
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


def _answer(
    screen: Screen, question: Question, trace: TraceWriter
) -> tuple[ToolResult | None, str | None]:
    reading = question.reading
    trace.emit(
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
    result, error = run_traced(screen.run, reading.sql, trace, question.id)
    if result is not None and result.truncated:
        # Some rows are missing, so a total worked out from them would be too low.
        return None, "there are too many rows to add up"
    return result, error
