"""A terminal command that can't use the database says so, and leaves an `error` (PRD NFR 8)."""

import time
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import psycopg
import psycopg.errors
import pytest

from redoubt.ask import ReadingResult, _run_reading_sql  # pyright: ignore[reportPrivateUsage]
from redoubt.cli import main
from redoubt.db.command import NO_CONNECTION, START_IT
from redoubt.db.errors import LOST, LOST_WHILE_SAVING, database_errors_traced, is_traced
from redoubt.query_isolation import QueryTimedOut, QueryUnavailable
from redoubt.reading import Reader
from redoubt.tools import ToolError
from redoubt.trace import ErrorEvent, RunEnd, TraceError, TraceEvent, TraceWriter, read_trace

ID = str(uuid4())
FILE = "export.csv"
COMMANDS = [
    ["proposals"],
    ["approve", ID],
    ["reject", ID],
    ["import", FILE, "--account", "Visa", "--profile", "card_debit_credit"],
    ["category", "add", "Pets"],
    ["rule", "add", "ACME", "Pets"],
    ["categorize"],
    ["suggestions"],
    ["correct", ID, "Pets"],
    ["demo-load"],
    ["web"],
]


@pytest.fixture
def traces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Settings of our own, with nothing listening on the port. Needs no Postgres."""
    monkeypatch.chdir(tmp_path)  # so that no real .env is read
    for role in ("APP", "ASK", "OWNER", "MAINT"):
        monkeypatch.setenv(f"REDOUBT_{role}_PASSWORD", "SECRET-password")
    monkeypatch.setenv("REDOUBT_DB_HOST", "127.0.0.1")
    monkeypatch.setenv("REDOUBT_DB_PORT", "1")
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / FILE).write_text("SECRET")
    return tmp_path / "traces"


def events(traces: Path) -> list[TraceEvent]:
    return [event for path in traces.glob("*/*.jsonl") for event in read_trace(path)]


@pytest.mark.parametrize("command", COMMANDS, ids=lambda c: c[0])
def test_a_command_with_the_database_down(
    command: list[str], traces: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    started = time.monotonic()
    assert main(command) == 1
    said = capsys.readouterr()
    assert said.out == ""
    assert time.monotonic() - started < 5  # it connects before it loads the packs
    assert said.err.startswith(f"error: {NO_CONNECTION}: ")
    assert said.err.count("\n") == 1 and START_IT in said.err
    (error,) = events(traces)
    assert isinstance(error, ErrorEvent)
    assert (error.where, error.message) == (f"redoubt {command[0]}", NO_CONNECTION)
    text = "".join(path.read_text() for path in traces.glob("*/*.jsonl")) + said.err
    assert "SECRET" not in text


def test_asking_with_the_database_down(traces: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ask", "How much did I spend in 2026?"]) == 1
    said = capsys.readouterr()
    assert "Check that the database runs, and its passwords in .env. Then ask again." in said.err
    assert "?" not in said.err  # it knows, so it must not ask
    found = events(traces)
    (error,) = [e for e in found if isinstance(e, ErrorEvent)]
    assert error.where == "reading"
    end = found[-1]
    assert isinstance(end, RunEnd) and end.stop_reason == "error"


def test_the_person_still_hears_about_the_database_when_the_trace_fails(
    traces: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    traces.write_text("a file where the folder should be")
    assert main(["proposals"]) == 1
    assert NO_CONNECTION in capsys.readouterr().err


class FakeConnection:
    """Connects, and is lost at the first query."""

    closed = True

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *_: object) -> None: ...

    def execute(self, *_: Any) -> None:
        raise psycopg.OperationalError("SECRET words of the driver")


def connect_to_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("psycopg.connect", lambda **_: FakeConnection())
    # The real one waits 10 seconds for a database of its own.
    monkeypatch.setattr("redoubt.review.installed_kinds", dict)


@pytest.mark.parametrize(
    ("command", "message"),
    [
        (["proposals"], LOST),
        (["suggestions"], LOST),
        (["suggestions", "--approve-above", "0.9"], LOST_WHILE_SAVING),
        (["approve", ID], LOST_WHILE_SAVING),
    ],
)
def test_a_command_that_loses_the_database(
    command: list[str],
    message: str,
    traces: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    connect_to_nothing(monkeypatch)
    assert main(command) == 1
    said = capsys.readouterr().err
    assert said == f"error: {message}. Check before you try again.\n"
    (error,) = events(traces)
    assert isinstance(error, ErrorEvent) and error.message == message


def test_an_error_already_in_a_trace_is_not_recorded_twice(
    traces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def show(*_: Any) -> None:
        with (
            TraceWriter(traces / "2026-01-01" / f"{ID}.jsonl", uuid4()) as trace,
            database_errors_traced(trace, "the work itself"),
        ):
            raise psycopg.OperationalError("gone")

    connect_to_nothing(monkeypatch)
    monkeypatch.setattr("redoubt.review.find_member", show)
    assert main(["proposals"]) == 1
    (error,) = events(traces)
    assert isinstance(error, ErrorEvent) and error.where == "the work itself"


def test_an_error_the_trace_could_not_hold_is_not_called_traced() -> None:
    class FullDisk:
        def emit(self, *_: Any, **__: Any) -> None:
            raise TraceError(28, "No space left on device")

    with (
        pytest.raises(psycopg.OperationalError) as caught,
        database_errors_traced(cast(TraceWriter, FullDisk()), "work"),
    ):
        raise psycopg.OperationalError("gone")
    assert not is_traced(caught.value)


def test_an_error_that_is_not_an_outage_is_recorded_too(
    traces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(*_: Any) -> None:
        raise psycopg.errors.UndefinedTable("SECRET")

    connect_to_nothing(monkeypatch)
    monkeypatch.setattr("redoubt.review.find_member", missing)
    assert main(["proposals"]) == 1
    (error,) = events(traces)
    assert isinstance(error, ErrorEvent)
    assert error.message == "the database could not finish: 42P01"


def test_the_finance_tools_call_an_outage_an_outage() -> None:
    from household_finance.spend import _tool_error  # pyright: ignore[reportPrivateUsage]

    assert _tool_error(QueryUnavailable("gone")).outage
    assert not _tool_error(QueryTimedOut("server_timeout")).outage


def test_a_question_that_loses_the_database_during_its_query_leaves_an_error(
    tmp_path: Path,
) -> None:
    class Gone:
        def run(self, sql: str) -> None:
            raise ToolError("the database connection was lost", outage=True)

    path = tmp_path / "run.jsonl"
    outcome = ReadingResult(uuid4(), None, {})
    with TraceWriter(path, uuid4()) as trace:
        _run_reading_sql(cast(Reader, Gone()), "select 1", trace, outcome)
    (error,) = [e for e in read_trace(path) if isinstance(e, ErrorEvent)]
    assert (error.where, error.message) == ("reading_sql", "the database connection was lost")
    assert outcome.error == error.message
