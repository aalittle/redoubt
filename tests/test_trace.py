"""The trace writer: flushes as it goes, ends once, and rejects invalid events and files."""

from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from redoubt.trace import (
    ErrorEvent,
    Notice,
    RouteEvent,
    RunEnd,
    TraceWriter,
    read_trace,
    trace_path,
)


def writer(tmp_path: Path) -> TraceWriter:
    run_id = uuid4()
    return TraceWriter(trace_path(tmp_path, run_id, date(2026, 11, 2)), run_id)


END = {
    "stop_reason": "answered",
    "answer": "a",
    "steps": 1,
    "tool_calls": 0,
    "tokens_in": 0,
    "tokens_out": 0,
    "latency_ms": 0,
}


def test_path_is_by_day_and_run(tmp_path: Path) -> None:
    run_id = uuid4()
    assert trace_path(tmp_path, run_id, date(2026, 11, 2)) == (
        tmp_path / "2026-11-02" / f"{run_id}.jsonl"
    )


def test_events_are_on_disk_before_the_file_closes(tmp_path: Path) -> None:
    with writer(tmp_path) as trace:
        trace.emit(Notice, text="still running")
        assert [e.type for e in read_trace(trace.path)] == ["notice"]


def test_seq_counts_up_and_events_round_trip(tmp_path: Path) -> None:
    with writer(tmp_path) as trace:
        trace.emit(Notice, text="one")
        trace.emit(RouteEvent, route="local", provider="fake", reason="test")
    events = read_trace(trace.path)
    assert [e.seq for e in events] == [0, 1]
    assert {e.run_id for e in events} == {trace.run_id}


def test_nothing_can_be_written_after_run_end(tmp_path: Path) -> None:
    with writer(tmp_path) as trace:
        trace.emit(RunEnd, **END)
        with pytest.raises(RuntimeError, match="last event"):
            trace.emit(Notice, text="too late")
    assert len(read_trace(trace.path)) == 1


def test_an_existing_trace_is_never_overwritten(tmp_path: Path) -> None:
    run_id = uuid4()
    path = trace_path(tmp_path, run_id, date(2026, 11, 2))
    with TraceWriter(path, run_id) as trace:
        trace.emit(Notice, text="first")
    with pytest.raises(FileExistsError):
        TraceWriter(path, run_id)


def test_invalid_event_fields_are_rejected(tmp_path: Path) -> None:
    with writer(tmp_path) as trace, pytest.raises(ValidationError):
        trace.emit(ErrorEvent, where="x", message="y", recoverable=True, surprise=1)


def test_reading_rejects_a_corrupt_line(tmp_path: Path) -> None:
    with writer(tmp_path) as trace:
        trace.emit(Notice, text="ok")
    with trace.path.open("a") as file:
        file.write('{"type": "made_up"}\n')
    with pytest.raises(ValidationError):
        read_trace(trace.path)
