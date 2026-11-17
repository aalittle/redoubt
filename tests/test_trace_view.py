"""`redoubt trace`: a run's trace as plain text, safe to print."""

import contextlib
import io
import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from fakes import FakeProvider, answer, calls

from redoubt.ask import RunQuery, run_ask
from redoubt.cli import main
from redoubt.db.packs import PackDb
from redoubt.db.settings import DbSettings
from redoubt.query_isolation import Column, QueryResult
from redoubt.trace import RunEnd, RunStart, TraceWriter, trace_path

QUESTION = "What did I spend on groceries in Q3?"
SQL = (
    "SELECT -SUM(amount) AS total FROM ask.transactions WHERE category = 'Groceries'"
    " AND posted_on >= '2026-07-01' AND posted_on < '2026-10-01' AND amount < 0"
)


@contextlib.contextmanager
def recorded(_: DbSettings, __: PackDb) -> Iterator[RunQuery]:
    yield lambda sql: QueryResult(
        columns=(Column("total", "numeric"),),
        rows=(("1234.56",),),
        row_limit_reached=False,
        byte_limit_reached=False,
        cut_values=(),
    )


def test_trace_shows_route_model_call_tool_call_tool_result_run_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(tmp_path))
    provider = FakeProvider(calls(("ask_spending", json.dumps({"sql": SQL}))), answer("Done."))
    out = io.StringIO()
    code = run_ask(
        QUESTION,
        settings=DbSettings(host="127.0.0.1", port=1, database="unused", secrets={}),
        trace_root=tmp_path,
        today=date(2026, 11, 2),
        provider_factory=lambda: provider,
        connect_queries=recorded,
        out=out,
        err=io.StringIO(),
    )
    assert code == 0
    run_id = out.getvalue().splitlines()[0].removeprefix("run: ")

    assert main(["trace", run_id]) == 0

    lines = capsys.readouterr().out.splitlines()
    kinds = [line.split(" ", 1)[0] for line in lines]
    wanted = ["route", "model_call", "tool_call", "tool_result", "model_call", "run_end"]
    assert [kind for kind in kinds if kind in wanted] == wanted
    by_kind = {kind: line for kind, line in zip(kinds, lines, strict=True)}
    assert '"ask_spending"' in by_kind["tool_call"]
    assert "ok=true" in by_kind["tool_result"] and "row_count=1" in by_kind["tool_result"]
    assert 'stop_reason="answered"' in by_kind["run_end"]


def test_trace_strips_control_characters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(tmp_path))
    run_id = uuid4()
    hostile = "ok\x1b[2J\x1b]8;;http://x\x07link\x1b]8;;\x07‮gnp.exe"
    with TraceWriter(trace_path(tmp_path, run_id, date(2026, 11, 2)), run_id) as trace:
        trace.emit(
            RunStart,
            session_id=uuid4(),
            membership_id=uuid4(),
            role="owner",
            surface="cli",
            agent="spend_analyst",
            pack="household_finance",
            user_input=hostile,
            harness_version="0",
            eval_mode=False,
        )
        trace.emit(
            RunEnd,
            stop_reason="answered",
            answer=hostile,
            steps=1,
            tool_calls=0,
            tokens_in=0,
            tokens_out=0,
            latency_ms=0,
        )

    assert main(["trace", str(run_id)]) == 0

    out = capsys.readouterr().out
    assert "ok" in out
    for character in ("\x1b", "\x07", "‮"):
        assert character not in out
    assert len(out.splitlines()) == 2


def test_trace_rejects_run_id_that_is_not_uuid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(tmp_path))

    assert main(["trace", "../../etc/passwd"]) == 1

    captured = capsys.readouterr()
    assert captured.err == "error: run id must be a UUID\n"
    assert captured.out == ""


def test_trace_for_an_unknown_run_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(tmp_path))

    assert main(["trace", str(uuid4())]) == 1

    assert "no trace for run" in capsys.readouterr().err
