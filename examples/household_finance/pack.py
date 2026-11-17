"""What the harness needs to know about this pack. Found through pyproject.toml entry points."""

from pathlib import Path

from household_finance.spend_analyst import PACK, make_ask_spending, make_spend_analyst
from redoubt.agents import PackSpec
from redoubt.db.packs import PackDb, PackRuntime

DB = PackDb(
    name=PACK,
    migrations_dir=Path(__file__).parent / "migrations",
    read_role="redoubt_ask",
    read_schema="ask",
)


def runtime_spec(runtime: PackRuntime) -> PackSpec:
    """The pack's tools and agents for one run, bound to the harness's query path."""
    return PackSpec(
        name=DB.name,
        read_schema=DB.read_schema,
        migrations_dir=DB.migrations_dir,
        tools=[make_ask_spending(runtime)],
        agents=[make_spend_analyst(runtime)],
    )
