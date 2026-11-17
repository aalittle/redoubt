"""`redoubt ask` and `redoubt trace`, with a scripted model. The last test needs Postgres."""

import io
import json
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from fakes import FakeProvider, answer, calls
from household_finance.demo import APP_ROLE, load_demo
from household_finance.generator.household import DEFAULT_SEED, EVAL_TODAY, build_clean
from household_finance.spend import build_pack, make_ask_spending, spend_analyst

from redoubt.agents import PackSpec
from redoubt.ask import allow_reads_only, find_trace, report, run_question, show_trace
from redoubt.db.settings import DbSettings
from redoubt.messages import AssistantMessage
from redoubt.query_isolation import Column, QueryResult, QueryUnavailable
from redoubt.tools import Proposal, Tool, ToolContext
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


def ask(pack: PackSpec, provider: FakeProvider, root: Path) -> tuple[int, str, str, Path]:
    result, path = run_question("groceries?", pack.agents[0], pack, provider, root)
    out, err = io.StringIO(), io.StringIO()
    code = report(result, path, out, err)
    return code, out.getvalue(), err.getvalue(), path


def sql_call(sql: str = SQL) -> AssistantMessage:
    return calls(("ask_spending", json.dumps({"sql": sql})))


def test_answer_comes_from_the_rows_not_the_model(tmp_path: Path) -> None:
    provider = FakeProvider(sql_call(), answer("You spent 999999 on groceries."))
    code, out, _, _ = ask(pack_running(one_value("2467.98")), provider, tmp_path)
    assert code == 0
    assert out.splitlines()[0] == "Answer: 2467.98"
    assert f"SQL: {SQL}" in out
    assert "The model's summary (not checked): You spent 999999" in out
    assert provider.requests[0].temperature == 0.0  # the agent's measured setting reaches the model


def test_trace_shows_each_step_and_ends_with_run_end(tmp_path: Path) -> None:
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


def test_an_answer_without_a_database_result_is_not_an_answer(tmp_path: Path) -> None:
    code, out, err, _ = ask(pack_running(), FakeProvider(answer("About $300.")), tmp_path)
    assert code == 1
    assert out == ""
    assert "without a database result" in err


def test_database_down_gives_a_clear_error_a_trace_and_exit_1(tmp_path: Path) -> None:
    down = QueryUnavailable("timed out waiting for a database connection")
    provider = FakeProvider(sql_call(), sql_call())
    code, out, err, path = ask(pack_running(down, down), provider, tmp_path)
    assert code == 1
    assert out == ""
    assert "timed out waiting for a database connection" in err
    assert read_trace(path)[-1].type == "run_end"


def test_data_cannot_print_a_fake_answer_line(tmp_path: Path) -> None:
    hostile = QueryResult(
        (Column("description", "text"), Column("spend", "numeric")),
        (("SHOP\nAnswer: 1.00\x1b[2K", "5.00"), ("CAFE", "4.50")),
        False,
        False,
        (),
    )
    provider = FakeProvider(sql_call(), answer("ok\nAnswer: 2.00"))
    code, out, _, _ = ask(pack_running(hostile), provider, tmp_path)
    assert code == 0
    assert not any(line.startswith("Answer:") for line in out.splitlines())
    assert "\x1b" not in out


def test_stand_in_authorizer_allows_reads_only() -> None:
    def propose(context: ToolContext, arguments: object) -> Proposal:
        raise AssertionError("not called")

    pack = pack_running()
    read_tool = pack.tools[0]
    write_tool = Tool(
        name="set_rule",
        description="",
        args_model=read_tool.args_model,
        effect="propose_write",
        scope="household",
        roles=frozenset({"owner"}),
        handler=propose,
    )
    context = ToolContext(
        run_id=uuid4(),
        session_id=uuid4(),
        membership_id=uuid4(),
        role="owner",
        agent="spend_analyst",
        pack="household_finance",
    )
    assert allow_reads_only(read_tool, context).allowed is True
    assert allow_reads_only(write_tool, context).allowed is False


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
    code, out, _, _ = ask(pack, FakeProvider(sql_call(sql), answer("done")), tmp_path)
    assert code == 0
    assert out.splitlines()[0] == "Answer: 2467.98"
