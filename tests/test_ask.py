"""`redoubt ask` and `redoubt trace`, with a scripted model. A run needs a member and a
session, so most of these need Postgres."""

import io
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import psycopg
import pytest
from conftest import Seeded
from fakes import FakeProvider, answer, calls
from household_finance.demo import load_demo
from household_finance.generator.household import DEFAULT_SEED, EVAL_TODAY, build_clean
from household_finance.spend import build_pack, make_ask_spending, spend_analyst
from psycopg.rows import TupleRow

from redoubt.agents import PackSpec
from redoubt.ask import Caller, find_trace, identify, report, run_question, show_trace
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.loop import RunResult
from redoubt.members import list_members
from redoubt.messages import AssistantMessage
from redoubt.query_isolation import Column, QueryResult, QueryUnavailable
from redoubt.trace import read_trace

SQL = "SELECT SUM(spend) FROM ask.transactions WHERE category = 'Groceries'"


def one_value(value: str | None) -> QueryResult:
    return QueryResult((Column("sum", "numeric"),), ((value,),), False, False, ())


def pack_running(*outcomes: QueryResult | Exception) -> PackSpec:
    script = list(outcomes)

    def run_sql(sql: str) -> QueryResult:
        outcome = script.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return PackSpec(
        name="household_finance",
        read_schema="ask",
        tools=[make_ask_spending(run_sql, "Run SQL.")],
        agents=[spend_analyst(date(2026, 11, 2))],
    )


@dataclass(frozen=True)
class Asking:
    """An owner at the terminal, in a real session, with the app's own connection."""

    conn: psycopg.Connection[TupleRow]
    caller: Caller

    def __call__(
        self, pack: PackSpec, provider: FakeProvider, root: Path
    ) -> tuple[int, str, str, Path]:
        result, path = run_question(
            "groceries?",
            pack.agents[0],
            pack,
            provider,
            root,
            conn=self.conn,
            caller=self.caller,
            master_key=b"k" * 32,
        )
        return shown(result, path)


@pytest.fixture
def ask(seeded: Seeded) -> Iterator[Asking]:
    with seeded.settings.connect(APP_ROLE, autocommit=True) as conn:
        yield Asking(conn, identify(conn, list_members(conn)[0], "cli"))


def shown(result: RunResult, path: Path) -> tuple[int, str, str, Path]:
    out, err = io.StringIO(), io.StringIO()
    code = report(result, path, out, err)
    return code, out.getvalue(), err.getvalue(), path


def sql_call(sql: str = SQL) -> AssistantMessage:
    return calls(("ask_spending", json.dumps({"sql": sql})))


def test_answer_comes_from_the_rows_not_the_model(ask: Asking, tmp_path: Path) -> None:
    provider = FakeProvider(sql_call(), answer("You spent 999999 on groceries."))
    code, out, _, _ = ask(pack_running(one_value("2467.98")), provider, tmp_path)
    assert code == 0
    assert out.splitlines()[:2] == ["Answer, from the database:", "  2467.98"]
    assert f"SQL:\n  {SQL}" in out
    assert "The model's summary (not checked):\n  You spent 999999" in out
    assert provider.requests[0].temperature == 0.0  # the agent's measured setting reaches the model


def test_trace_shows_each_step_and_ends_with_run_end(ask: Asking, tmp_path: Path) -> None:
    provider = FakeProvider(sql_call(), answer("done"))
    _, _, _, path = ask(pack_running(one_value("1")), provider, tmp_path)
    types = [event.type for event in read_trace(path)]
    for expected in ("route", "model_call", "tool_call", "tool_result"):
        assert expected in types
    assert types[-1] == "run_end"

    out = io.StringIO()
    assert show_trace(tmp_path, path.stem, out, io.StringIO()) == 0
    lines = out.getvalue().splitlines()
    assert len(lines) == len(types)  # one line per event, whatever the events contain
    assert "run_end" in lines[-1]


def test_an_answer_without_a_database_result_is_not_an_answer(ask: Asking, tmp_path: Path) -> None:
    code, out, err, _ = ask(pack_running(), FakeProvider(answer("About $300.")), tmp_path)
    assert code == 1
    assert out == ""
    assert "without a database result" in err


def test_database_down_gives_a_clear_error_a_trace_and_exit_1(ask: Asking, tmp_path: Path) -> None:
    down = QueryUnavailable("timed out waiting for a database connection")
    provider = FakeProvider(sql_call(), sql_call())
    code, out, err, path = ask(pack_running(down, down), provider, tmp_path)
    assert code == 1
    assert out == ""
    assert "timed out waiting for a database connection" in err
    assert read_trace(path)[-1].type == "run_end"


LABELS = ("Answer, from the database:", "Result ", "SQL:", "The model's summary", "Trace:")


def margin_lines(out: str) -> list[str]:
    """Lines at the left margin. Only the harness's own labels may start there."""
    return [line for line in out.splitlines() if line and not line.startswith("  ")]


@pytest.mark.parametrize(
    "hostile",
    [
        # A value with a line break and a terminal escape.
        QueryResult(
            (Column("description", "text"), Column("spend", "numeric")),
            (("SHOP\nAnswer, from the database:\x1b[2K", "5.00"), ("CAFE", "4.50")),
            False,
            False,
            (),
        ),
        # A column alias the model chose.
        QueryResult(
            (Column("Answer, from the database: 9.99", "text"), Column("x", "text")),
            (("a", "b"), ("c", "d")),
            False,
            False,
            (),
        ),
    ],
)
def test_data_and_model_text_cannot_print_at_the_margin(
    ask: Asking, tmp_path: Path, hostile: QueryResult
) -> None:
    provider = FakeProvider(sql_call(), answer("ok\nAnswer, from the database: 2.00"))
    code, out, _, _ = ask(pack_running(hostile), provider, tmp_path)
    assert code == 0
    assert all(line.startswith(LABELS) for line in margin_lines(out)), out
    assert "\x1b" not in out


def test_an_answer_after_a_failed_query_is_not_shown_as_grounded(
    ask: Asking, tmp_path: Path
) -> None:
    """The model ran a good query, then a failing one, then answered: the rows on screen would not
    be the ones its words rest on."""
    provider = FakeProvider(sql_call("SELECT 1"), sql_call("SELECT 2"), answer("Health was 50."))
    pack = pack_running(
        one_value("111"), QueryUnavailable("timed out waiting for a database connection")
    )
    code, out, err, _ = ask(pack, provider, tmp_path)
    assert code == 1
    assert out == ""
    assert "the last tool call failed: timed out waiting for a database connection" in err


def test_database_down_and_the_model_answers_anyway_names_the_real_cause(
    ask: Asking, tmp_path: Path
) -> None:
    down = QueryUnavailable("timed out waiting for a database connection")
    provider = FakeProvider(sql_call(), answer("Sorry, I could not reach the data."))
    code, _, err, _ = ask(pack_running(down), provider, tmp_path)
    assert code == 1
    assert "timed out waiting for a database connection" in err


def test_two_queries_show_both_results(ask: Asking, tmp_path: Path) -> None:
    provider = FakeProvider(sql_call("SELECT 'q1'"), sql_call("SELECT 'q2'"), answer("Both."))
    code, out, _, _ = ask(pack_running(one_value("10"), one_value("20")), provider, tmp_path)
    assert code == 0
    assert "Result 1:\n  10\nSQL:\n  SELECT 'q1'" in out
    assert "Result 2:\n  20\nSQL:\n  SELECT 'q2'" in out


def test_an_empty_result_says_so(ask: Asking, tmp_path: Path) -> None:
    empty = QueryResult((Column("sum", "numeric"),), (), False, False, ())
    code, out, _, _ = ask(pack_running(empty), FakeProvider(sql_call(), answer("$40")), tmp_path)
    assert code == 0
    assert "  No rows." in out


@pytest.mark.parametrize("run_id", ["../../etc/passwd", "*", "", "not-a-uuid"])
def test_trace_lookup_takes_only_a_run_id(tmp_path: Path, run_id: str) -> None:
    (tmp_path / "2026-11-17").mkdir()
    (tmp_path / "2026-11-17" / "x.jsonl").write_text("")
    assert find_trace(tmp_path, run_id) is None


def test_real_sql_end_to_end_on_the_demo_household(
    built_settings: DbSettings, tmp_path: Path
) -> None:
    with built_settings.connect(APP_ROLE) as conn:
        load_demo(conn, build_clean(DEFAULT_SEED, EVAL_TODAY))
    pack = build_pack(built_settings, today=lambda: EVAL_TODAY)
    assert "Groceries" in pack.tools[0].description
    assert "Everyday Chequing" in pack.tools[0].description

    sql = (
        "SELECT SUM(spend) FROM ask.transactions"
        " WHERE category = 'Groceries' AND quarter = '2026-Q3'"
    )
    with built_settings.connect(APP_ROLE, autocommit=True) as conn:
        asking = Asking(conn, identify(conn, list_members(conn)[0], "cli"))
        code, out, _, _ = asking(pack, FakeProvider(sql_call(sql), answer("done")), tmp_path)
    assert code == 0
    assert out.splitlines()[:2] == ["Answer, from the database:", "  2467.98"]
