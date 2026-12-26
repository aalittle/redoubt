"""The spend analyst: one tool that runs model-written SQL, and the agent that uses it.

The instructions and tool description are the ones measured in the R7B spike (#18,
docs/spikes/r7b.md), with today's date and the category and account names filled in from the
database rather than written in. Change them and the published accuracy no longer applies.
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from household_finance.home import MonthFigures
from household_finance.kinds import KINDS, MEMORY_TYPES
from household_finance.letter import LetterScreen
from household_finance.model_categories import categorizer
from household_finance.reading import FinanceReader, SetAside, Vocabulary
from household_finance.regular_screen import RegularScreen
from household_finance.screens import SURFACE
from household_finance.stores import Same
from household_finance.suggest_matches import store_matcher
from household_finance.suggest_payments import payment_sorter
from household_finance.trips_screen import TripsScreen
from household_finance.typed import AskingScreen
from household_finance.year import YearScreen
from redoubt.agents import AgentSpec, PackSpec, RoutingPolicy
from redoubt.db.settings import DbSettings, load_settings
from redoubt.memory import suggest_tool
from redoubt.query_isolation import (
    MAX_READING_CHARS,
    QueryError,
    QueryResult,
    QueryTimedOut,
    QueryUnavailable,
    ReadLogin,
    run_generated_sql,
)
from redoubt.tools import Table, Tool, ToolContext, ToolError, ToolResult

READ_ROLE = "redoubt_ask"
NO_NAMES = "could not read the names of your categories, accounts and stores"
CHECK_IT = "Check that the database runs, and its passwords in .env. Then ask again."
PAGE, MAX_PAGES = 400, 50  # names read at a time, and at most: 20,000
ROWS_TO_MODEL = 50  # as in the spike: enough for a breakdown, small enough for the context

INSTRUCTIONS = """You answer questions about a household's spending by writing one SQL query.
Today's date is {today}.
Rules:
- Use the ask_spending tool. Compute totals, counts, and averages in SQL, never by hand.
- Use spend for anything about spending. It is positive for purchases, negative for refunds, and
  0 for income and transfers, so SUM(spend) already leaves those out.
- A purchase is spend > 0. A refund is spend < 0.
- Use amount only for income and transfers. In amount, money in is positive.
- Filter dates with the columns year (2026), quarter ('2026-Q3'), or month ('2026-08'). Only
  filter by date when the question names a time period.
- Merchants are in description as raw bank text, like 'STARBUCKS #7781', so always match them
  with ILIKE '%name%'. Merchants are not categories.
- To count rows use COUNT(*).
- For several periods, return one row per period with GROUP BY. For the last N months use
  month IN (...), counting back from the most recent full month.

Examples:
How much did I spend on Health in Q1 2026?
SELECT SUM(spend) FROM ask.transactions WHERE category = 'Health' AND quarter = '2026-Q1'
What are my 5 biggest Shopping purchases?
SELECT description, spend FROM ask.transactions WHERE category = 'Shopping' ORDER BY spend DESC
LIMIT 5
What was my Shopping total for each month of 2025?
SELECT month, SUM(spend) AS total FROM ask.transactions WHERE category = 'Shopping' AND year = 2025
GROUP BY month ORDER BY month
How many times did I go to Canadian Tire?
SELECT COUNT(*) FROM ask.transactions WHERE description ILIKE '%canadian tire%'
What did I earn in 2025?
SELECT SUM(amount) FROM ask.transactions WHERE category = 'Income' AND year = 2025
How many purchases over $100 did I make in 2025?
SELECT COUNT(*) FROM ask.transactions WHERE spend > 100 AND year = 2025
How much did I get back in refunds on Shopping?
SELECT SUM(spend) FROM ask.transactions WHERE category = 'Shopping' AND spend < 0
What was my highest monthly total on Health?
SELECT month, SUM(spend) AS total FROM ask.transactions WHERE category = 'Health' GROUP BY month
ORDER BY total DESC LIMIT 1
How much did I move out of savings?
SELECT SUM(amount) FROM ask.transactions WHERE account = 'High Interest Savings' AND is_transfer
AND amount < 0"""

DESCRIPTION = (
    "Run one read-only PostgreSQL SELECT against the view ask.transactions and return rows. "
    "Columns: posted_on date, year int, month text ('2026-08'), quarter text ('2026-Q3'), "
    "spend numeric (see rules), amount numeric, status text ('posted' or 'pending'), "
    "description text (the merchant), category text (may be null), account text, "
    "account_kind text ('checking', 'savings', or 'credit'), is_transfer boolean."
)


class AskSpendingArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sql: str = Field(description="A single SELECT statement", max_length=4000)


def _tool_error(error: QueryError) -> ToolError:
    outage = isinstance(error, QueryUnavailable)
    return ToolError(str(error), blocked=error.blocked, outage=outage)


def _names(settings: DbSettings, sql: str) -> list[str]:
    """Every name the query gives, in pages: one query returns at most 500 rows."""
    login = ReadLogin(settings, READ_ROLE)
    names: list[str] = []
    for page in range(MAX_PAGES):
        page_sql = f"{sql} limit {PAGE} offset {page * PAGE}"
        result = run_generated_sql(login, READ_ROLE, page_sql)
        names += [row[0] for row in result.rows if row[0] is not None]
        if result.truncated:  # by its size
            break
        if len(result.rows) < PAGE:
            return names
    # A cut list would hide names. Fail, and let the caller go without.
    raise QueryError(f"name list cut short: {sql}")


# One column, because `_names` reads one. Few rows are ever left out, or wait for an answer.
SET_ASIDE = (
    "select json_build_array(posted_on, description, category, account, status, amount::text,"
    " not left_out, trip)::text from ask.transactions where left_out"
    " or (money_in is not null and coalesce(money_in_answer, 'unsure') = 'unsure')"
    " order by posted_on, id"
)


def _set_aside(text: str) -> SetAside:
    day, description, category, account, status, amount, waiting, trip = json.loads(text)
    return SetAside(
        date.fromisoformat(day),
        description,
        category,
        account,
        status,
        Decimal(amount),
        waiting,
        trip,
    )


MATCHES = "select json_build_array(store, names)::text from ask.store_matches order by id"


def _same(text: str) -> Same:
    store, names = json.loads(text)
    return Same(store, names)


def describe_tool(categories: Sequence[str], accounts: Sequence[str]) -> str:
    """The tool description, with the names the model must spell exactly. Empty lists are left
    out rather than shown empty, which would tell the model no categories exist."""
    parts = [DESCRIPTION]
    if categories:
        parts.append(f"Categories, spelled exactly: {', '.join(categories)}.")
    if accounts:
        parts.append(f"Accounts, spelled exactly: {', '.join(accounts)}.")
    return " ".join(parts)


def to_tool_result(sql: str, result: QueryResult) -> ToolResult:
    columns = [column.name for column in result.columns]
    shown = result.rows[:ROWS_TO_MODEL]
    cut = len(result.rows) > ROWS_TO_MODEL or result.truncated
    data: dict[str, object] = {"columns": columns, "rows": [list(row) for row in shown]}
    if cut:
        data["note"] = f"only the first {len(shown)} rows are shown"
    return ToolResult(
        data=data,
        summary=sql,
        row_count=len(result.rows),
        truncated=cut,
        table=Table(tuple(columns), tuple(shown)),
    )


def make_ask_spending(run_sql: Callable[[str], QueryResult], description: str) -> Tool[Any]:
    def handler(context: ToolContext, arguments: AskSpendingArgs) -> ToolResult:
        try:
            result = run_sql(arguments.sql)
        except QueryError as error:
            # The model sees the message once and may fix its SQL (the one-repair rule).
            raise _tool_error(error) from None
        return to_tool_result(arguments.sql, result)

    return Tool(
        name="ask_spending",
        description=description,
        args_model=AskSpendingArgs,
        effect="read",
        scope="household",
        roles=frozenset({"owner", "viewer"}),
        handler=handler,
    )


def spend_analyst(today: date, reader: FinanceReader | None = None) -> AgentSpec:
    return AgentSpec(
        name="spend_analyst",
        pack="household_finance",
        description="Answers questions about spending with one SQL query.",
        instructions=INSTRUCTIONS.format(today=today.isoformat()),
        tools=frozenset({"ask_spending"}),
        temperature=0.0,  # as measured
        reader=reader,
        routing=RoutingPolicy(routes=("local", "api")),
        memory_reads=frozenset(kind.name for kind in MEMORY_TYPES),
    )


NOTE_TAKER = """You keep notes about one member of a household, for other assistants to use.
When they tell you something to remember, call suggest_memory once with one short sentence.
- preference: how they like answers to look.
- alias: another name they use for a shop, a person or an account.
- decision: something they have decided to treat in a certain way.
They approve each note themselves. If there is nothing to remember, say so and call no tool."""


def note_taker() -> AgentSpec:
    """Apart from the spend analyst, whose instructions and one tool are what was measured."""
    return AgentSpec(
        name="note_taker",
        pack="household_finance",
        description="Suggests notes to remember. The member approves each one.",
        instructions=NOTE_TAKER,
        tools=frozenset({"suggest_memory"}),
        temperature=0.0,
        memory_writes=frozenset(kind.name for kind in MEMORY_TYPES),
    )


def build_pack(
    settings: DbSettings | None = None, today: Callable[[], date] = date.today
) -> PackSpec:
    """The pack's tools and agents. Reads category and account names as the read role; if the
    database is down the lists are left out, and the run itself will report the outage: the reader
    refuses to read, and a model's query fails."""
    settings = settings or load_settings()
    categories: list[str] = []
    accounts: list[str] = []
    descriptions: list[str] = []
    same: list[Same] = []
    trips: list[str] = []
    left_out: list[str] | None = None  # unknown until read: an answer must not hide it
    set_aside: list[SetAside] | None = None  # the same
    unavailable: str | None = None
    try:  # one failure skips the rest: each lookup would wait for the database again
        categories = _names(settings, "select name from ask.categories order by name")
        accounts = _names(
            settings, "select distinct account from ask.transactions order by account"
        )
        descriptions = _names(
            settings, "select distinct description from ask.transactions order by 1"
        )
        # Before what is left out, so that a failure here leaves that unknown: no total is given.
        same = [_same(text) for text in _names(settings, MATCHES)]
        trips = _names(settings, "select name from ask.trips order by 1")
        left_out = _names(
            settings, "select name from ask.categories where not in_totals order by 1"
        )
        set_aside = [_set_aside(text) for text in _names(settings, SET_ASIDE)]
    except QueryUnavailable as error:  # its message is one of our own
        unavailable = f"{NO_NAMES}: {error}. {CHECK_IT}"
    except QueryTimedOut:
        unavailable = f"{NO_NAMES}: the database took too long. Try again."
    except QueryError:
        pass  # e.g. `redoubt db setup` not run since an update; the reading says so

    def run_sql(sql: str) -> QueryResult:
        return run_generated_sql(ReadLogin(settings, READ_ROLE), READ_ROLE, sql)

    def run_ours(sql: str) -> QueryResult:
        """For SQL built from a reading. The model's own never comes this way."""
        login = ReadLogin(settings, READ_ROLE)
        return run_generated_sql(login, READ_ROLE, sql, max_chars=MAX_READING_CHARS)

    vocab = Vocabulary.from_names(
        descriptions, categories, accounts, left_out, set_aside, same, trips
    )
    reader = FinanceReader(vocab, today(), make_reading_runner(run_ours), unavailable)
    rows = make_rows_runner(run_ours)
    home = MonthFigures(reader, today())
    year = YearScreen(reader, today(), rows)
    regular = RegularScreen(reader, today(), rows)
    return PackSpec(
        name="household_finance",
        supports_synthetic=True,
        read_schema="ask",
        tools=[
            make_ask_spending(run_sql, describe_tool(categories, accounts)),
            suggest_tool(MEMORY_TYPES, for_agent="spend_analyst"),
        ],
        proposal_kinds=tuple(KINDS.values()),
        surface=replace(
            SURFACE,
            screens=(year, regular, TripsScreen(reader, rows)),
            letter=LetterScreen(home, rows),
            asking=AskingScreen(home, year, regular, rows),
        ),
        agents=[
            spend_analyst(today(), reader),
            note_taker(),
            categorizer(),
            store_matcher(),
            payment_sorter(),
        ],
        memory_types=MEMORY_TYPES,
    )


def make_reading_runner(run_sql: Callable[[str], QueryResult]) -> Callable[[str], ToolResult]:
    """Run a reading's SQL the same way as the model's: as the read role, through query
    isolation, with the same limits but for its length. A failure is a ToolError, as for any read
    tool."""

    def run(sql: str) -> ToolResult:
        try:
            return to_tool_result(sql, run_sql(sql))
        except QueryError as error:
            raise _tool_error(error) from None

    return run


def make_rows_runner(run_sql: Callable[[str], QueryResult]) -> Callable[[str], ToolResult]:
    """The rows behind a figure, for a person to look through: as many as query isolation returns,
    not the few that a model gets. `truncated` says when there are more."""

    def run(sql: str) -> ToolResult:
        try:
            result = run_sql(sql)
        except QueryError as error:
            raise _tool_error(error) from None
        columns = tuple(column.name for column in result.columns)
        return ToolResult(
            data={},  # no model sees these
            summary=sql,
            row_count=len(result.rows),
            truncated=result.truncated,
            table=Table(columns, tuple(result.rows)),
        )

    return run
