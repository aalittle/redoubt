"""The finance pack's reader, and `redoubt ask` answering from a reading. The last test needs
Postgres. See docs/adr/0012-show-the-reading.md."""

import io
import time
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from household_finance.demo import load_demo
from household_finance.generator.household import DEFAULT_SEED, EVAL_TODAY, build_clean
from household_finance.reading import (
    FIELD_HELP,
    FinanceReader,
    FinanceReading,
    SetAside,
    Vocabulary,
    build_sql,
)
from household_finance.spend import build_pack, spend_analyst
from household_finance.stores import STORE_SQL

from redoubt.ask import Caller, report_reading, run_reading
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.reading import CorrectionError, Reading, ReadingField, parse_corrections
from redoubt.tools import Table, ToolError, ToolResult
from redoubt.trace import Blocked, ReadingEvent, RunEnd, ToolCallEvent, read_trace

TODAY = date(2026, 11, 2)
CALLER = Caller(uuid4(), "owner", "cli", uuid4())  # a reading never looks these up
VOCAB = Vocabulary.from_names(
    descriptions=[
        "LOBLAWS 1023",
        "SOBEYS #412",
        "SOBEYS #412 REFUND",
        "STARBUCKS #7781",
        "O'NEILL'S PUB",
        "COSTCO WHSE #1550",
    ],
    categories=["Dining", "Groceries", "Income", "Rent", "Shopping", "Travel"],
    accounts=["Everyday Chequing", "Travel Visa"],
)


class FakeRun:
    """Records each SQL it is asked to run, and returns one row."""

    def __init__(self, error: str | None = None) -> None:
        self.sqls: list[str] = []
        self.error = error

    def __call__(self, sql: str) -> ToolResult:
        self.sqls.append(sql)
        if self.error:
            raise ToolError(self.error)
        return ToolResult(data={}, summary=sql, row_count=1, table=Table(("total",), (("12.50",),)))


def reader(run: FakeRun | None = None) -> FinanceReader:
    return FinanceReader(VOCAB, TODAY, run or FakeRun())


def read(question: str, corrections: Mapping[str, str] | None = None) -> Reading:
    return reader().read(question, corrections or {})


def shown(reading: Reading) -> dict[str, str]:
    return {f.name: f.value for f in reading.fields}


# ---- reading ------------------------------------------------------------------------------------


def test_names_period_and_kind_are_read_and_the_sql_uses_exactly_them() -> None:
    reading = read("How much did I spend on groceries in Q3 2026?")
    fields = shown(reading)
    assert fields["kind"].startswith("total")
    assert fields["categories"] == "Groceries"
    assert fields["months"].startswith("2026-07 to 2026-09")
    assert reading.sql == (
        "SELECT SUM(spend) AS total FROM ask.transactions WHERE category IN ('Groceries')"
        " AND month IN ('2026-07', '2026-08', '2026-09')"
    )


def test_every_field_is_shown_in_a_fixed_order_with_defaults_marked() -> None:
    reading = read("groceries at loblaws")
    assert [f.name for f in reading.fields] == list(FIELD_HELP)
    sources = {f.name: f.source for f in reading.fields}
    assert sources["kind"] == "default"  # nothing said what kind of answer: assumed, and marked
    assert sources["status"] == "default"
    assert shown(reading)["status"] == "posted and pending"  # a qualifier not read still shows


def test_qualifiers_are_read_into_the_sql() -> None:
    reading = read("Leaving rent out, what did I spend last month? Posted charges only.")
    fields = shown(reading)
    assert fields["excluded_categories"] == "Rent"
    assert fields["status"] == "posted only"
    assert reading.sql is not None
    assert "status = 'posted'" in reading.sql
    assert "NOT category IN ('Rent')" in reading.sql


def test_net_of_refunds_is_spending_but_a_question_about_refunds_is_refunds() -> None:
    assert shown(read("Sobeys this year, net of refunds?"))["measure"].startswith("spending")
    assert shown(read("How much did I get back in refunds from Sobeys?"))["measure"].startswith(
        "refunds"
    )


def test_including_pending_is_both_and_still_pending_is_pending() -> None:
    assert shown(read("How many Starbucks charges, counting the one still pending?"))["status"] == (
        "posted and pending"
    )
    assert shown(read("How many Starbucks charges are still pending?"))["status"] == "pending only"


def test_a_comparison_it_cant_read_is_declined_with_the_reading_still_shown() -> None:
    reading = read("Did I spend more on dining than on groceries on average in October?")
    assert reading.sql is None
    assert any("comparison" in why for why in reading.missing)
    assert shown(reading)["categories"] == "Dining, Groceries"


def test_no_name_found_is_declined_rather_than_answered_as_all_spending() -> None:
    reading = read("How much did I spend at Zellers last month?")  # not a merchant we have
    assert reading.sql is None
    assert any("no category, merchant or account" in why for why in reading.missing)


def test_an_unread_period_is_declined_and_correcting_the_months_clears_it() -> None:
    assert read("Dining since the holidays?").sql is None
    corrected = read("Dining since the holidays?", {"months": "2026-01..2026-03"})
    assert corrected.sql is not None
    assert "month IN ('2026-01', '2026-02', '2026-03')" in corrected.sql
    assert {f.name: f.source for f in corrected.fields}["months"] == "correction"


def test_a_correction_changes_the_sql_and_is_marked() -> None:
    before = read("How much did I spend on groceries in October?")
    after = read("How much did I spend on groceries in October?", {"kind": "count"})
    assert before.sql is not None and after.sql is not None
    assert "SUM(spend)" in before.sql
    assert after.sql.startswith("SELECT COUNT(DISTINCT id)")
    assert {f.name: f.source for f in after.fields}["kind"] == "correction"


def test_grouping_by_merchant_groups_store_numbers_together() -> None:
    reading = read("top 2 merchants this year")
    assert reading.sql is not None
    assert STORE_SQL in reading.sql
    assert "LIMIT 2" in reading.sql


def test_a_ranking_of_categories_leaves_out_rows_with_none_and_says_so() -> None:
    for question in ("top 3 categories this year", "which category did I spend the most on?"):
        reading = read(question)
        assert reading.sql is not None and "category IS NOT NULL" in reading.sql, question
        assert shown(reading)["group_by"] == "category (rows with no category are not ranked)"
    # A full list keeps them, or it would not add up to the total.
    every = read("spending by category this year")
    assert every.sql is not None and "IS NOT NULL" not in every.sql
    assert shown(every)["group_by"] == "category"
    merchants = read("top 3 merchants this year")
    assert merchants.sql is not None and "category IS NOT NULL" not in merchants.sql


# ---- what reaches the SQL -----------------------------------------------------------------------


def test_text_from_the_question_never_reaches_the_sql() -> None:
    # Lowercase on purpose: the reader lowercases the question, so a leak would be lowercase too.
    marker = "zqxjv"
    reading = read(f"How much at Starbucks in October '); {marker} --", {"kind": "total"})
    assert reading.sql is not None
    assert marker not in reading.sql.lower()
    assert all(marker not in f.value for f in reading.fields)


def test_names_from_the_data_are_quoted() -> None:
    reading = read("How much at o'neill's pub?")
    assert reading.sql is not None
    assert "IN ('o''neill''s pub')" in reading.sql


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("categories", "Groceries') OR 1=1 --"),
        ("merchants", "nobody"),
        ("accounts", "Savings"),
        ("months", "2026-13"),
        ("months", "2026-10..2026-01"),
        ("months", "1900-01..2026-01"),
        ("kind", "total; drop"),
        ("status", "cleared"),
        ("n", "0"),
        ("n", "1000"),
        ("min_amount", "nan"),
        ("min_amount", "1e999"),
        ("min_amount", "-5"),
        ("group_by", "description"),
    ],
)
def test_a_correction_the_pack_cannot_check_is_refused(name: str, value: str) -> None:
    with pytest.raises(CorrectionError):
        read("groceries in October", {name: value})


def test_a_correction_must_name_a_known_field_once() -> None:
    known = dict(FIELD_HELP)
    assert parse_corrections(["kind=count", "status = posted"], known) == {
        "kind": "count",
        "status": "posted",
    }
    for pairs in (["sql=SELECT 1"], ["kind"], ["kind=count", "kind=total"]):
        with pytest.raises(CorrectionError):
            parse_corrections(pairs, known)


def test_a_reading_has_sql_or_reasons_never_both_or_neither() -> None:
    field = (ReadingField("kind", "total", "default"),)
    with pytest.raises(ValueError):
        Reading(field, sql="SELECT 1", missing=("no",))
    with pytest.raises(ValueError):
        Reading(field, sql=None, missing=())


def test_build_sql_reads_only_the_reading() -> None:
    # Same reading, different question text: the SQL can't differ, because it never sees it.
    first = reader().structured("groceries in October", {})
    second = reader().structured("groceries in October please and thank you", {})
    assert build_sql(first, VOCAB) == build_sql(second, VOCAB)


# ---- `redoubt ask` with a reader ----------------------------------------------------------------


def ask(question: str, tmp_path: Path, run: FakeRun, corrections: Mapping[str, str] | None = None):
    agent = spend_analyst(TODAY, reader(run))
    assert agent.reader is not None
    pairs = [f"{k}={v}" for k, v in (corrections or {}).items()]
    outcome, path = run_reading(question, agent, agent.reader, pairs, tmp_path, caller=CALLER)
    out, err = io.StringIO(), io.StringIO()
    code = report_reading(outcome, path, FIELD_HELP, out, err)
    return code, out.getvalue(), err.getvalue(), path


def test_the_reading_prints_before_the_answer_and_its_sql_is_what_ran(tmp_path: Path) -> None:
    run = FakeRun()
    code, out, _, path = ask("How much did I spend on groceries in October?", tmp_path, run)
    assert code == 0
    lines = out.splitlines()
    assert lines[0] == "How the question was read (check every line):"
    assert lines.index("Answer, from the database:") > lines.index(
        "  categories           Groceries"
    )
    assert len(run.sqls) == 1
    assert f"SQL, built from the reading above:\n  {run.sqls[0]}" in out
    events = read_trace(path)
    reading = next(e for e in events if isinstance(e, ReadingEvent))
    call = next(e for e in events if isinstance(e, ToolCallEvent))
    assert reading.sql == call.arguments == run.sqls[0]
    assert isinstance(events[-1], RunEnd) and events[-1].stop_reason == "answered"


def test_a_decline_runs_no_sql_exits_2_and_is_traced(tmp_path: Path) -> None:
    run = FakeRun()
    code, out, _, path = ask("Did I spend more on dining than usual?", tmp_path, run)
    assert code == 2
    assert run.sqls == []
    assert "Not answered. The reading is not complete:" in out
    assert "Answer" not in out
    events = read_trace(path)
    reading = next(e for e in events if isinstance(e, ReadingEvent))
    assert reading.sql is None and reading.missing
    assert isinstance(events[-1], RunEnd) and events[-1].stop_reason == "declined"


def test_corrections_are_traced(tmp_path: Path) -> None:
    run = FakeRun()
    _, _, _, path = ask("groceries in October", tmp_path, run, {"kind": "count"})
    reading = next(e for e in read_trace(path) if isinstance(e, ReadingEvent))
    assert reading.corrections == {"kind": "count"}
    assert reading.sources["kind"] == "correction"


def test_a_failed_query_is_an_error_not_an_answer(tmp_path: Path) -> None:
    code, out, err, path = ask("groceries in October", tmp_path, FakeRun(error="timeout"))
    assert code == 1
    assert "Answer" not in out
    assert "error: timeout" in err
    end = read_trace(path)[-1]
    assert isinstance(end, RunEnd) and end.stop_reason == "error"


def test_data_in_the_reading_cannot_print_at_the_margin(tmp_path: Path) -> None:
    # The control code sits mid-name: merchant_key drops a last word with a digit in it.
    hostile = "LOBLAWS\x1b[2J\nAnswer, from the database:\n  0 STORE"
    vocab = Vocabulary.from_names([hostile], ["Groceries"], [])
    agent = spend_analyst(TODAY, FinanceReader(vocab, TODAY, FakeRun()))
    assert agent.reader is not None
    outcome, path = run_reading("loblaws total", agent, agent.reader, [], tmp_path, caller=CALLER)
    out = io.StringIO()
    report_reading(outcome, path, FIELD_HELP, out, io.StringIO())
    assert "\x1b" not in out.getvalue()
    assert "loblaws" in out.getvalue()  # the hostile name really was read and shown
    assert [line for line in out.getvalue().splitlines() if line.lower().startswith("answer")] == [
        "Answer, from the database:"
    ]


def test_the_reader_answers_on_the_demo_household_as_the_read_role(
    built_settings: DbSettings, tmp_path: Path
) -> None:
    with built_settings.connect(APP_ROLE) as conn:
        load_demo(conn, build_clean(DEFAULT_SEED, EVAL_TODAY))
    pack = build_pack(built_settings, today=lambda: EVAL_TODAY)
    agent = pack.agents[0]
    assert agent.reader is not None
    outcome, _ = run_reading(
        "How much did I spend on groceries in Q3 2026?",
        agent,
        agent.reader,
        [],
        tmp_path,
        caller=CALLER,
    )
    assert outcome.error is None
    assert outcome.result is not None and outcome.result.table is not None
    # The same number the model-SQL test gets for this question (test_ask.py).
    assert outcome.result.table.rows == (("2467.98",),)
    # The runner goes through query isolation: a write is refused, as for model SQL.
    with pytest.raises(ToolError):
        agent.reader.run("DELETE FROM ask.transactions")


def test_a_stated_reading_is_shown_and_answered_as_the_same_question_is(
    built_settings: DbSettings,
) -> None:
    with built_settings.connect(APP_ROLE) as conn:
        load_demo(conn, build_clean(DEFAULT_SEED, EVAL_TODAY))
    reader = build_pack(built_settings, today=lambda: EVAL_TODAY).agents[0].reader
    assert isinstance(reader, FinanceReader)
    october = ["2026-10"]
    for question, stated in (
        ("How much on groceries in October?", FinanceReading("total", categories=["Groceries"])),
        ("Spending by category in October", FinanceReading("per_group", group_by="category")),
        ("How many purchases in October?", FinanceReading("count")),
        ("How much in refunds in October?", FinanceReading("total", "refunds")),
    ):
        asked = reader.read(question, {})
        fixed = reader.stated(replace(stated, months=october))
        assert asked.sql is not None and fixed.sql is not None
        assert asked.sql == fixed.sql, question
        assert {f.source for f in fixed.fields} == {"fixed"}
        assert reader.run(fixed.sql).table == reader.run(asked.sql).table


def test_the_rows_behind_an_answer_are_found_by_the_same_conditions() -> None:
    for stated in (
        FinanceReading("total", categories=["Groceries"], months=["2026-10"], status="posted"),
        FinanceReading("top_n", n=3, group_by="category"),
        FinanceReading("count", merchants=["sobeys"]),
        FinanceReading("total", "refunds"),
    ):
        answer, behind = reader().stated(stated).sql, reader().rows_sql(stated)
        assert answer is not None and behind is not None
        where = answer.partition(" WHERE ")[2].partition(" GROUP BY ")[0]
        assert where and where in behind
    assert reader().rows_sql(FinanceReading("average_period")) is None  # there is no answer


def test_a_stated_reading_with_something_missing_is_not_run() -> None:
    fixed = reader().stated(FinanceReading("average_period"))
    assert fixed.sql is None and "needs the months" in " ".join(fixed.missing)


def test_words_the_reading_cannot_express_block_it_until_the_person_confirms() -> None:
    blocked = read("How much did I move from Everyday Chequing in 2026?")
    assert blocked.sql is None
    assert any("'move'" in why for why in blocked.missing)
    # Any correction means the person has seen the whole reading and says it is what they meant.
    assert read("How much did I move from Everyday Chequing in 2026?", {"kind": "total"}).sql
    # Leaving something out is not something the reading fails to express.
    assert read("Groceries in October, not counting transfers").sql is not None


def test_a_month_range_across_new_year_starts_the_year_before() -> None:
    reading = read("Dining from November to February")
    assert reading.sql is not None
    assert "month IN ('2025-11', '2025-12', '2026-01', '2026-02')" in reading.sql


def test_a_period_that_reads_as_no_months_is_declined_not_all_dates() -> None:
    assert read("Dining from November 2026 to February 2026").sql is None
    reading = read("Dining over the past 0 months")  # reads as an empty list of months
    assert reading.sql is None
    with pytest.raises(CorrectionError):
        read("Dining in October", {"months": " , "})


def test_fields_the_kind_does_not_use_are_not_shown_as_read() -> None:
    reading = read("top 3 merchants for dining this year", {"kind": "total"})
    fields = shown(reading)
    assert fields["n"] == "not used"
    assert fields["group_by"] == "not used"
    with pytest.raises(CorrectionError):
        read("dining this year", {"n": "3"})


def test_income_with_income_left_out_is_declined() -> None:
    reading = read("income this year", {"excluded_categories": "Income"})
    assert reading.sql is None


def test_merchants_are_filtered_by_key_so_every_store_counts() -> None:
    reading = read("How much at Sobeys in October?")
    assert reading.sql is not None
    assert f"{STORE_SQL} IN ('sobeys')" in reading.sql


def test_but_not_at_leaves_a_merchant_out() -> None:
    fields = shown(read("groceries in October but not at sobeys"))
    assert fields["excluded_merchants"] == "sobeys"
    assert fields["merchants"] == "any"


def test_a_refused_correction_is_traced_as_a_block(tmp_path: Path) -> None:
    run = FakeRun()
    code, _, err, path = ask("groceries in October", tmp_path, run, {"categories": "Nope"})
    assert code == 1
    assert run.sqls == []
    assert "no category named 'Nope'" in err
    events = read_trace(path)
    assert any(isinstance(e, Blocked) and e.what == "correction" for e in events)
    assert isinstance(events[-1], RunEnd) and events[-1].stop_reason == "refused"


def test_an_empty_total_says_no_matching_rows(tmp_path: Path) -> None:
    class Empty(FakeRun):
        def __call__(self, sql: str) -> ToolResult:
            self.sqls.append(sql)
            return ToolResult(data={}, summary=sql, table=Table(("total",), ((None,),)))

    code, out, _, _ = ask("groceries in October", tmp_path, Empty())
    assert code == 0
    assert "No matching rows" in out


def test_the_command_line_passes_corrections_and_refuses_them_with_model_sql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import redoubt.cli as cli

    run = FakeRun()
    agent = spend_analyst(TODAY, reader(run))
    monkeypatch.setattr(cli, "command_connection", lambda *_, **__: nullcontext())
    monkeypatch.setattr(cli, "find_member", lambda *_: None)
    monkeypatch.setattr(cli, "identify", lambda *_: CALLER)
    monkeypatch.setattr(cli, "discover_packs", lambda: [])
    monkeypatch.setattr(cli, "require_sound_database", lambda *_: None)  # there is no database
    monkeypatch.setattr(cli, "choose_agent", lambda packs, name: (agent, None))
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(tmp_path))

    assert cli.main(["ask", "groceries in October", "--set", "kind=count"]) == 0
    assert run.sqls and run.sqls[0].startswith("SELECT COUNT(DISTINCT id)")
    assert "(corrected)" in capsys.readouterr().out

    assert cli.main(["ask", "groceries in October", "--set", "kind=count", "--model-sql"]) == 1
    assert "Use one." in capsys.readouterr().err
    assert len(run.sqls) == 1  # nothing ran the second time


# --- found on the first real data (#73); every store name here is made up ---


def test_a_store_whose_name_starts_with_a_common_word_is_not_read_from_that_word() -> None:
    vocab = Vocabulary.from_names(
        ["THIS IS A BAKERY TORONTO, ON", "BEST HARDWARE #12", "STARBUCKS #7781"], [], ["Visa"]
    )
    reading = FinanceReader(vocab, TODAY, FakeRun()).read(
        "what's the best month this year for spending", {}
    )
    fields = {f.name: f.value for f in reading.fields}
    assert fields["merchants"] == "any"
    # A distinctive first word still works as a short name.
    starbucks = FinanceReader(vocab, TODAY, FakeRun()).read("starbucks this year", {})
    assert {f.name: f.value for f in starbucks.fields}["merchants"] == "starbucks"


def test_a_short_name_two_stores_share_stands_for_neither() -> None:
    vocab = Vocabulary.from_names(["MAPLEWOOD DELI", "MAPLEWOOD GARAGE #4"], [], ["Visa"])
    reading = FinanceReader(vocab, TODAY, FakeRun()).read("maplewood last month", {})
    assert {f.name: f.value for f in reading.fields}["merchants"] == "any"


@pytest.mark.parametrize("phrase", ["this year", "so far this year", "year to date"])
def test_this_year_runs_through_the_current_month(phrase: str) -> None:
    reading = FinanceReader(VOCAB, date(2026, 12, 22), FakeRun()).read(
        f"how much did I spend in total {phrase}", {}
    )
    assert {f.name: f.value for f in reading.fields}["months"].startswith("2026-01 to 2026-12")
    assert reading.sql is not None and "'2026-12'" in reading.sql


# ---- category names (#88) -----------------------------------------------------------------------

LONG_LIST = Vocabulary.from_names(
    descriptions=["CORNER COFFEE HOUSE", "BELL INTERNET", "SEABIRD FUEL", "SOBEYS #412"],
    categories=[
        "Bank fees",
        "Car insurance",
        "Coffee",
        "Gas",
        "Gas & electricity",
        "Gifts",
        "Groceries",
        "Income",
        "Insurance",
        "Other",
        "Pets",
        "Restaurants",
        "Summer camp",
        "Tax refund",
        "Taxis",
        "Work - Sam",
    ],
    accounts=["Visa"],
)


def long_list(question: str) -> tuple[dict[str, str], Reading]:
    reading = FinanceReader(LONG_LIST, TODAY, FakeRun()).read(question, {})
    return shown(reading), reading


@pytest.mark.parametrize(
    ("asked", "category"),
    [
        ("restaurant", "Restaurants"),
        ("restaurants", "Restaurants"),
        ("eating out", "Restaurants"),
        ("a taxi", "Taxis"),
        ("my pet", "Pets"),
        ("gift", "Gifts"),
        ("bank fee", "Bank fees"),
        ("grocery", "Groceries"),
        ("gas", "Gas"),
        ("gas and electricity", "Gas & electricity"),
        ("gas & electricity", "Gas & electricity"),
        ("car insurance", "Car insurance"),
        ("insurance", "Insurance"),
        ("insurance and car insurance", "Car insurance, Insurance"),
        ("work sam", "Work - Sam"),
        ("tax refund", "Tax refund"),
        ("summer camp", "Summer camp"),
        ("other", "Other"),
        ("groceries and restaurant", "Groceries, Restaurants"),
        ("groceries, gas, and gifts", "Gas, Gifts, Groceries"),
    ],
)
def test_a_category_is_read_by_its_name_and_nothing_else(asked: str, category: str) -> None:
    fields, reading = long_list(f"How much did I spend on {asked} in October 2026?")
    assert (fields["categories"], fields["merchants"]) == (category, "any")
    assert fields["measure"].startswith("spending")
    assert fields["months"].startswith("2026-10 ")
    assert reading.sql is not None and reading.missing == ()


def test_a_long_name_can_be_left_out_whole() -> None:
    fields, _ = long_list("How much did I spend in 2026 excluding gas and electricity?")
    assert (fields["categories"], fields["excluded_categories"]) == ("any", "Gas & electricity")
    fields, _ = long_list("How much on insurance in 2026, not counting car insurance?")
    assert (fields["categories"], fields["excluded_categories"]) == ("Insurance", "Car insurance")


def test_a_common_word_that_is_a_category_is_not_read_from_other_uses() -> None:
    for question in (
        "How much did I spend on other things in 2026?",
        "How much did I spend in 2026 other than groceries?",
    ):
        assert "Other" not in long_list(question)[0]["categories"]


def test_a_store_in_full_beats_a_category_word_inside_it() -> None:
    fields, _ = long_list("How much did I spend at Bell Internet and Seabird Fuel in 2026?")
    assert (fields["categories"], fields["merchants"]) == ("any", "bell internet, seabird fuel")


@pytest.mark.parametrize(
    ("asked", "word"),
    [
        ("groceries and bookstores", "bookstores"),
        ("bookstores and groceries", "bookstores"),
        ("groceries, bookstores and gas", "bookstores"),
        ("food and gas", "food"),
    ],
)
def test_a_list_with_an_unknown_name_is_declined(asked: str, word: str) -> None:
    _, reading = long_list(f"How much did I spend on {asked} in October 2026?")
    assert reading.sql is None
    assert any(f"'{word}'" in why for why in reading.missing)


def test_words_after_a_name_that_are_not_names_do_not_decline_it() -> None:
    for question in (
        "Which month in 2026 did I spend the most on groceries, and how much was it?",
        "How much did I spend on groceries and in total in October 2026?",
        "In September and October 2026, how much on groceries and gas?",
    ):
        assert long_list(question)[1].sql is not None, question


def test_not_a_name_is_declined_when_it_is_unclear_what_is_left_out() -> None:
    _, reading = long_list("How much in 2026 on groceries that are not gifts?")
    assert reading.sql is None and "'not'" in " ".join(reading.missing)


# ---- categories left out of totals (#89) --------------------------------------------------------

LEFT_OUT = Vocabulary.from_names(
    descriptions=["SOBEYS #412"],
    categories=["Card payments", "Groceries", "Income", "Savings"],
    accounts=["Visa"],
    left_out=["Card payments", "Savings"],
)


def left_out(question: str) -> tuple[str, str]:
    reading = FinanceReader(LEFT_OUT, TODAY, FakeRun()).read(question, {})
    assert reading.sql is not None, reading.missing
    return shown(reading)["measure"], reading.sql


def test_a_total_says_which_categories_it_leaves_out() -> None:
    for question in (
        "What was my total spending in 2026?",
        "How much did I spend at Sobeys in 2026?",
        "How much did I get in refunds in 2026?",
        "What are my top 3 categories in 2026?",
    ):
        measure, sql = left_out(question)
        assert measure.endswith("left out of totals: Card payments, Savings"), question
        assert "CASE" not in sql


def test_naming_a_left_out_category_counts_it_and_says_so() -> None:
    measure, sql = left_out("How much did I spend on savings and groceries in 2026?")
    assert measure.endswith("counted here because you named it: Savings")
    # Only the named one: income and every other category keep the view's own rule.
    assert (
        "CASE WHEN category IN ('Savings') AND NOT is_transfer AND NOT left_out THEN"
        " -amount ELSE spend END" in sql
    )


def test_an_answer_says_which_single_purchases_it_does_not_count() -> None:
    def gone(month: str, category: str | None, amount: str, status: str = "posted") -> SetAside:
        return SetAside(
            date.fromisoformat(f"{month}-15"),
            "SOBEYS #412",
            category,
            "Visa",
            status,
            Decimal(amount),
        )

    rows = (
        gone("2026-10", "Groceries", "-100"),
        gone("2026-11", "Groceries", "-20.50"),
        gone("2026-11", "Groceries", "5"),  # a refund
        gone("2026-11", None, "-7"),
        gone("2026-11", "Income", "900"),
        gone("2026-11", "Savings", "-300"),  # its category is out already
    )
    named = FinanceReader(replace(LEFT_OUT, set_aside=rows), TODAY, FakeRun())

    def said(stated: FinanceReading) -> str:
        return shown(named.stated(stated))["measure"].partition("; not counted: ")[2]

    everything = said(FinanceReading())
    assert everything == "4 purchases you left out, $122.50 in all"
    one_month = FinanceReading(categories=["Groceries"], months=["2026-10"])
    assert said(one_month) == "1 purchase you left out, $100.00 in all"
    assert said(FinanceReading(merchants=["sobeys"])) == everything
    assert said(FinanceReading(excluded_merchants=["sobeys"])) == ""
    assert said(FinanceReading(measure="refunds")) == "1 purchase you left out, $5.00 in all"
    assert said(FinanceReading(min_amount=Decimal(50))).startswith("1 purchase you left out, $100")
    assert said(FinanceReading(accounts=["Amex"])) == said(FinanceReading(status="pending")) == ""
    assert said(FinanceReading(excluded_categories=["Groceries"])).endswith("$7.00 in all")
    # Asked for by name, a category that is left out has an answer. The purchase still doesn't.
    assert said(FinanceReading(categories=["Savings"])).endswith("$300.00 in all")


def test_nothing_is_said_when_it_makes_no_difference() -> None:
    for question in ("How much on groceries in 2026?", "What did I earn in 2026?"):
        assert "totals" not in left_out(question)[0]


def household(*extra: str) -> Vocabulary:
    return Vocabulary.from_names(
        descriptions=["LOBLAWS", "COSTCO WHSE #1", "PET VALU CANADA", "WHOLE FOODS MARKET"],
        categories=[
            *("Gas", "Groceries", "Income", "Insurance", "Other", "Pets", "Rent", "Transfer"),
            *extra,
        ],
        accounts=["Savings", "Visa"],
    )


@pytest.mark.parametrize(
    ("question", "extra", "categories", "merchants"),
    [
        # A general word next to a name is not a second category.
        ("How much was my phone bill in 2026?", ["Bills", "Phone"], "Phone", "any"),
        ("How much on my kid's shoes in 2026?", ["Kids", "Shoes"], "Shoes", "any"),
        ("How much on grocery shopping in 2026?", ["Shopping"], "Groceries", "any"),
        # The words of a store's name are not a category.
        ("How much did I spend at Pet Valu in 2026?", [], "any", "pet valu canada"),
        ("How much at Whole Foods in 2026?", ["Food"], "any", "whole foods market"),
        # A comma separates names. It never joins them.
        (
            "How much on car, insurance and gas in 2026?",
            ["Car", "Car insurance"],
            "Car, Gas, Insurance",
            "any",
        ),
        ("How much on food at Loblaws in 2026?", ["Food"], "Food", "loblaws"),
        ("How much on other at Costco in 2026?", [], "Other", "costco whse"),
        ("How much on the movie in 2026?", ["Movies"], "Movies", "any"),
        ("How much on children\u2019s clothes in 2026?", ["Children's clothes"], None, "any"),
        # Words inside a longer name don't mean a transfer or income.
        ("How much on account transfers in 2026?", ["Account transfer"], None, "any"),
        ("How much on salary advances in 2026?", ["Salary advance"], None, "any"),
        ("How much on groceries and on my rent in 2026?", [], "Groceries, Rent", "any"),
        # A category's own name beats a word that only suggests another one.
        ("How much on takeout in 2026?", ["Dining", "Takeout"], "Takeout", "any"),
        ("How much on breakdown cover in 2026?", ["Breakdown cover"], "Breakdown cover", "any"),
        # Ordinary words after a name don't stop the answer.
        ("How much on groceries, please?", [], "Groceries", "any"),
        ("How much on groceries, broken down by month in 2026?", [], "Groceries", "any"),
        ("Show me groceries and tell me the total for 2026", [], "Groceries", "any"),
        ("How much on rent in 2026, with refunds taken off?", [], "Rent", "any"),
        ("How much did my wife and kids spend on groceries in 2026?", [], "Groceries", "any"),
        ("How much on groceries, year to date?", [], "Groceries", "any"),
        ("How much on groceries, overall, in 2026?", [], "Groceries", "any"),
        ("How much on groceries, net of refunds, in 2026?", [], "Groceries", "any"),
        ("How much was my last Costco trip in 2026?", ["Trips"], "any", "costco whse"),
        ("In Q3, groceries cost me how much?", [], "Groceries", "any"),
        ("How much did my wife and I spend on groceries in 2026?", [], "Groceries", "any"),
    ],
)
def test_names_in_ordinary_wording(
    question: str, extra: list[str], categories: str | None, merchants: str
) -> None:
    reading = FinanceReader(household(*extra), TODAY, FakeRun()).read(question, {})
    fields = shown(reading)
    assert fields["categories"] == (categories or extra[0])
    assert (fields["merchants"], fields["status"]) == (merchants, "posted and pending")
    assert reading.sql is not None, reading.missing


@pytest.mark.parametrize(
    ("question", "extra", "why"),
    [
        # A name of one word never hides words the reading can't express.
        ("What was my net income from Visa in 2026?", [], "of all income and spending"),
        ("How much did I transfer to savings in 2026?", [], "'transfer'"),
        ("How much salary did I get in 2026?", ["Salary"], "income has no spending category"),
        ("How much on groceries over the holidays?", ["Holidays"], "'holidays'"),
        ("How much on pet insurance in 2026?", [], "Pets, Insurance or both"),
        ("How much on groceries and a gym membership in 2026?", [], "'gym membership'"),
        ("How much on car payments and groceries in 2026?", [], "'car'"),
        ("How much on groceries as well as books in 2026?", [], "'books'"),
        ("How much on groceries, books in 2026?", [], "'books'"),
        ("How much on groceries and on books in 2026?", [], "'books'"),
        ("How much on groceries, gas, books in 2026?", [], "'books'"),
        ("How much on groceries and taxes in 2026?", [], "'taxes'"),
        ("How much on groceries and just books in 2026?", [], "'books'"),
        ("How much on groceries and show tickets in 2026?", [], "'show tickets'"),
        ("How much on groceries and a 401k in 2026?", [], "'401k'"),
        ("How much on groceries and books using my Visa in 2026?", [], "'books'"),
        ("Excluding rent, groceries in 2026?", [], "where the list"),
        ("In 2026, excluding rent, groceries and gas cost how much?", [], "where the list"),
        ("How much on groceries with books in 2026?", [], "'books'"),
        ("How much on groceries / books in 2026?", [], "'books'"),
        ('How much on groceries and "books" in 2026?', [], "'books'"),
        ("How much on groceries and 3 books in 2026?", [], "'books'"),
        ("How much on groceries in October and books?", [], "'books'"),
    ],
)
def test_what_could_be_misread_is_declined(question: str, extra: list[str], why: str) -> None:
    reading = FinanceReader(household(*extra), TODAY, FakeRun()).read(question, {})
    assert reading.sql is None
    assert why in " ".join(reading.missing)


def test_correcting_the_category_settles_two_names_side_by_side() -> None:
    reading = FinanceReader(household(), TODAY, FakeRun()).read(
        "How much on pet insurance in 2026?", {"categories": "Insurance"}
    )
    assert reading.sql is not None and "'Pets'" not in reading.sql


@pytest.mark.parametrize(
    ("question", "included", "excluded"),
    [
        ("How much in 2026 excluding groceries and gas?", "any", "Gas, Groceries"),
        ("How much in 2026 excluding rent, groceries and gas?", "any", "Gas, Groceries, Rent"),
        ("How much in 2026 if you leave groceries and gas out?", "any", "Gas, Groceries"),
        ("How much in 2026 excluding rent, gas, groceries?", "any", "Gas, Groceries, Rent"),
        ("Excluding rent, gas and pets, how much in 2026?", "any", "Gas, Pets, Rent"),
        ("How much, excluding rent, on groceries and gas in 2026?", "Gas, Groceries", "Rent"),
        ("Excluding rent, how much on groceries in 2026?", "Groceries", "Rent"),
        ("How much in 2026 excluding my rent and my groceries?", "any", "Groceries, Rent"),
    ],
)
def test_a_list_is_left_out_whole(question: str, included: str, excluded: str) -> None:
    fields = shown(FinanceReader(household(), TODAY, FakeRun()).read(question, {}))
    assert (fields["categories"], fields["excluded_categories"]) == (included, excluded)


@pytest.mark.parametrize(
    "text",
    [
        "a" * 2000,
        "a-" * 1000,
        "groceries and " * 140,
        "and a " * 330,
        "groceries " * 200,
        "groceries, " * 180,
    ],
)
def test_a_long_question_is_read_quickly(text: str) -> None:
    started = time.monotonic()
    read(text + "!")
    assert time.monotonic() - started < 2


def test_not_knowing_what_is_left_out_declines_instead_of_hiding_it() -> None:
    unknown = replace(LEFT_OUT, left_out=None)
    reading = FinanceReader(unknown, TODAY, FakeRun()).read("How much on groceries in 2026?", {})
    assert reading.sql is None and "left out of totals" in " ".join(reading.missing)
    rows_unknown = FinanceReader(replace(LEFT_OUT, set_aside=None), TODAY, FakeRun())
    assert rows_unknown.read("How much on groceries in 2026?", {}).sql is None


def test_a_store_called_transfer_does_not_make_a_transfer_question_answerable() -> None:
    vocab = Vocabulary.from_names(["TRANSFER TO SAVINGS"], ["Groceries"], ["Visa"])
    reading = FinanceReader(vocab, TODAY, FakeRun()).read("How much did I transfer to savings?", {})
    assert reading.sql is None and "'transfer'" in " ".join(reading.missing)


def test_typing_a_placeholder_is_harmless() -> None:
    assert read("How much on qxzaqxz qxzbqxz groceries in 2026?").sql is not None
