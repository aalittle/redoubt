"""`redoubt ask`: the number, SQL and rows, and what happens when Postgres is down."""

import contextlib
import io
import json
import socket
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fakes import FakeProvider, answer, calls

from redoubt import ask
from redoubt.ask import RunQuery, connect_read_queries, run_ask
from redoubt.cli import main
from redoubt.db.packs import PackDb
from redoubt.db.settings import DbSettings
from redoubt.providers.base import ModelProvider
from redoubt.query_isolation import Column, QueryResult
from redoubt.trace import ErrorEvent, RunEnd, RunStart, read_trace

QUESTION = "What did I spend on groceries in Q3?"
GROCERIES_Q3 = (
    "SELECT -SUM(amount) AS total FROM ask.transactions WHERE category = 'Groceries'"
    " AND posted_on >= '2026-07-01' AND posted_on < '2026-10-01' AND amount < 0"
)
TODAY = date(2026, 11, 2)
NO_DB = DbSettings(host="127.0.0.1", port=1, database="unused", secrets={})


def one_value(value: str) -> QueryResult:
    return QueryResult(
        columns=(Column("total", "numeric"),),
        rows=((value,),),
        row_limit_reached=False,
        byte_limit_reached=False,
        cut_values=(),
    )


def recorded(result: QueryResult, seen: list[str]) -> ask.ConnectQueries:
    """A stand-in for the database: returns `result` for any SQL and records the SQL."""

    @contextlib.contextmanager
    def connect(_: DbSettings, __: PackDb) -> Iterator[RunQuery]:
        def run_query(sql: str) -> QueryResult:
            seen.append(sql)
            return result

        yield run_query

    return connect


def ask_with(
    provider: ModelProvider, connect: ask.ConnectQueries, root: Path, settings: DbSettings = NO_DB
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = run_ask(
        QUESTION,
        settings=settings,
        trace_root=root,
        today=TODAY,
        provider_factory=lambda: provider,
        connect_queries=connect,
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue()


def groceries_call() -> str:
    return json.dumps({"sql": GROCERIES_Q3})


def test_groceries_q3_prints_number_sql_and_rows(tmp_path: Path) -> None:
    provider = FakeProvider(calls(("ask_spending", groceries_call())), answer("Done."))
    seen: list[str] = []

    code, out, err = ask_with(provider, recorded(one_value("1234.56"), seen), tmp_path)

    assert code == 0, err
    lines = out.splitlines()
    run_line = next(line for line in lines if line.startswith("run: "))
    run_id = run_line.removeprefix("run: ")
    assert list(tmp_path.glob(f"*/{run_id}.jsonl"))
    assert "answer: 1234.56" in lines
    assert f"  {GROCERIES_Q3}" in lines
    rows_at = lines.index("rows (1):")
    assert lines[rows_at + 1 : rows_at + 3] == ["total", "1234.56"]
    assert seen == [GROCERIES_Q3]
    # The agent's prompt carries today's date, so "Q3" can resolve.
    assert "2026-11-02" in str(provider.requests[0].messages[0])


def test_number_comes_from_sql_not_prose(tmp_path: Path) -> None:
    provider = FakeProvider(
        calls(("ask_spending", json.dumps({"sql": "select 1"}))),
        answer("You spent $999.00 on groceries."),
    )

    code, out, err = ask_with(provider, recorded(one_value("412.30"), []), tmp_path)

    assert code == 0, err
    assert "answer: 412.30" in out.splitlines()
    assert "999" not in out + err


def test_no_number_unless_one_row_one_numeric_column(tmp_path: Path) -> None:
    provider = FakeProvider(
        calls(("ask_spending", json.dumps({"sql": "select 1"}))), answer("It was 5.")
    )

    code, out, _ = ask_with(provider, recorded(one_value("SOBEYS"), []), tmp_path)

    assert code == 0
    assert not any(line.startswith("answer:") for line in out.splitlines())
    assert "5" not in out.replace("run: ", "").split("sql:")[1]


def test_answer_without_a_query_exits_non_zero(tmp_path: Path) -> None:
    code, out, err = ask_with(
        FakeProvider(answer("About 999.")), recorded(one_value("1"), []), tmp_path
    )

    assert code == 1
    assert "without running a query" in err
    assert "999" not in out + err


def closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_postgres_down_clear_message_trace_and_nonzero_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    port = closed_port()
    monkeypatch.setenv("REDOUBT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("REDOUBT_DB_HOST", "127.0.0.1")
    monkeypatch.setenv("REDOUBT_DB_PORT", str(port))
    monkeypatch.setenv("REDOUBT_ASK_PASSWORD", "test-only")
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(tmp_path / "traces"))

    def must_not_load() -> ModelProvider:
        pytest.fail("the model loaded although the database was down")

    monkeypatch.setattr(ask, "load_model", must_not_load)

    code = main(["ask", QUESTION])

    captured = capsys.readouterr()
    assert code == 1
    expected = f"Database not reachable at 127.0.0.1:{port}. Is `docker compose up` running?"
    assert expected in captured.err
    files = list((tmp_path / "traces").glob("*/*.jsonl"))
    assert len(files) == 1
    events = read_trace(files[0])
    assert [type(event) for event in events] == [RunStart, ErrorEvent, RunEnd]
    assert isinstance(events[1], ErrorEvent) and events[1].where == "database"
    assert isinstance(events[2], RunEnd) and events[2].stop_reason == "error"


def test_groceries_q3_on_hand_made_data(built_settings: DbSettings, tmp_path: Path) -> None:
    from household_finance.demo_data import build_rows, load

    load(built_settings)
    expected_cents = sum(
        -row.amount_cents
        for row in build_rows()
        if row.category == "Groceries"
        and date(2026, 7, 1) <= row.posted_on < date(2026, 10, 1)
        and row.amount_cents < 0
    )
    sessions: list[str | None] = []

    @contextlib.contextmanager
    def checked(settings: DbSettings, pack: PackDb) -> Iterator[RunQuery]:
        with connect_read_queries(settings, pack) as run_query:
            yield run_query
            sessions.append(run_query("select session_user::text as who").rows[0][0])

    provider = FakeProvider(calls(("ask_spending", groceries_call())), answer("Done."))
    code, out, err = ask_with(provider, checked, tmp_path, built_settings)

    assert code == 0, err
    number = next(line for line in out.splitlines() if line.startswith("answer: "))
    assert Decimal(number.removeprefix("answer: ")) == Decimal(expected_cents) / 100
    assert expected_cents > 0
    assert f"  {GROCERIES_Q3}" in out.splitlines()
    assert "rows (1):" in out.splitlines()
    assert sessions == ["redoubt_ask"]
