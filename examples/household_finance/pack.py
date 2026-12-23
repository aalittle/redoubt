"""What the harness needs to know about this pack. Found through a pyproject.toml entry point."""

from pathlib import Path

from household_finance.evals.suites import SUITES
from household_finance.spend import build_pack
from redoubt.db.packs import PackDb

DB = PackDb(
    name="household_finance",
    migrations_dir=Path(__file__).parent / "migrations",
    read_role="redoubt_ask",
    read_schema="ask",
    build=build_pack,
    evals=SUITES,
)
