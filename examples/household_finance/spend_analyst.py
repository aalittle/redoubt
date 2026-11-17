"""The `ask_spending` tool and the `spend_analyst` agent: questions about spending, answered in SQL.

The SQL runs through the PackRuntime's `run_query`, which the harness binds to redoubt_ask and
query isolation. This module never opens a connection.
"""

from pydantic import BaseModel, ConfigDict, Field

from redoubt.agents import AgentSpec, AnyTool
from redoubt.db.packs import PackRuntime
from redoubt.query_isolation import QueryError
from redoubt.tools import Role, Tool, ToolContext, ToolError, ToolResult

PACK = "household_finance"
ROWS_TO_MODEL = 50

INSTRUCTIONS = """You answer questions about a household's money by writing one PostgreSQL query.
Today's date is {today}.
Call ask_spending with a single SELECT over the ask schema. Then answer in one short sentence.

ask.transactions columns:
- id uuid
- posted_on date
- amount numeric(12,2): negative is money out, positive is money in
- status text: 'posted' or 'pending'
- description text
- category text, or null if uncategorized. One of: Dining, Gas, Groceries, Health, Income,
  Rent, Shopping, Subscriptions, Transfer, Travel, Utilities
- account text
- account_kind text: 'checking', 'savings' or 'credit'
- is_transfer boolean

ask.categories columns: id, name, parent_id.

Spending is money out: sum -amount over rows with amount < 0. A quarter is calendar: Q1 is
January to March, Q3 is July to September. A quarter or month without a year means the most
recent one that has ended. For a total, return exactly one row and one column named total."""


class AskSpendingArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sql: str = Field(description="One PostgreSQL SELECT over the ask schema.")


def make_ask_spending(runtime: PackRuntime) -> AnyTool:
    def ask_spending(_: ToolContext, args: AskSpendingArgs) -> ToolResult:
        try:
            result = runtime.run_query(args.sql)
        except QueryError as error:
            raise ToolError(str(error)) from None
        rows = [list(row) for row in result.rows[:ROWS_TO_MODEL]]
        return ToolResult(
            data={"columns": [column.name for column in result.columns], "rows": rows},
            summary=f"{len(result.rows)} rows",
            row_count=len(result.rows),
            truncated=result.truncated or len(result.rows) > ROWS_TO_MODEL,
        )

    everyone: frozenset[Role] = frozenset({"owner", "viewer"})
    return Tool(
        "ask_spending",
        "Run one read-only SQL SELECT over the ask schema and return its columns and rows.",
        AskSpendingArgs,
        "read",
        "household",
        everyone,
        ask_spending,
    )


def make_spend_analyst(runtime: PackRuntime) -> AgentSpec:
    return AgentSpec(
        name="spend_analyst",
        pack=PACK,
        description="Answers questions about spending with SQL over the ask views.",
        instructions=INSTRUCTIONS.format(today=runtime.today.isoformat()),
        tools=frozenset({"ask_spending"}),
    )
