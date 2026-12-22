"""The trace writer: flushes as it goes, ends once, and rejects invalid events and files."""

from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from redoubt.trace import (
    FIELD_LIMIT,
    ErrorEvent,
    Notice,
    ProposalEvent,
    RouteEvent,
    RunEnd,
    TraceError,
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
    with pytest.raises(TraceError, match="exists"):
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


def _emit_notice_payload(tmp_path: Path, payload: Any) -> dict[str, Any]:
    run_id = uuid4()
    with TraceWriter(trace_path(tmp_path, run_id, date(2026, 11, 2)), run_id) as trace:
        trace.emit(ProposalEvent, proposal_id=uuid4(), kind="k", payload=payload, reason="r")
    event = read_trace(trace.path)[0]
    assert isinstance(event, ProposalEvent)
    return event.payload


def test_long_strings_are_capped_however_deeply_nested(tmp_path: Path) -> None:
    long = "x" * (FIELD_LIMIT + 10)
    payload = _emit_notice_payload(tmp_path, {"a": {"b": [long]}, "c": (long,), "d": long})
    for value in (payload["a"]["b"][0], payload["c"][0], payload["d"]):
        assert len(value) < FIELD_LIMIT + 100
        assert "truncated" in value


def test_bad_unicode_is_replaced_in_values_keys_and_sets(tmp_path: Path) -> None:
    payload = _emit_notice_payload(
        tmp_path, {"a\ud800": ["b\ud800"], "s": {"c\ud800"}, "n": {"m": "d\ud800"}}
    )
    assert payload == {"a?": ["b?"], "s": ["c?"], "n": {"m": "d?"}}


def test_long_keys_stay_distinct_when_cut(tmp_path: Path) -> None:
    shared = "k" * (FIELD_LIMIT + 5)
    payload = _emit_notice_payload(tmp_path, {shared + "1": 1, shared + "2": 2})
    assert len(payload) == 2
    assert all(len(key) < FIELD_LIMIT + 100 for key in payload)


def test_pydantic_values_in_a_payload_are_cleaned(tmp_path: Path) -> None:
    class Inner(BaseModel):
        text: str

    payload = _emit_notice_payload(tmp_path, {"m": Inner(text="x\ud800")})
    assert payload == {"m": {"text": "x?"}}
