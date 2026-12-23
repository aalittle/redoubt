"""How a domain pack declares its database needs, and how the harness finds packs."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING

from redoubt.agents import PackSpec

if TYPE_CHECKING:  # it imports this module
    from redoubt.evals import Suite

ENTRY_POINT_GROUP = "redoubt.packs"


@dataclass(frozen=True)
class PackDb:
    name: str
    migrations_dir: Path
    read_role: str  # the only role generated SQL for this pack runs as (ADR 0005 rule 4)
    read_schema: str  # the only schema that role can see
    # Builds the pack's tools and agents. Called when a command needs them, not at discovery,
    # so `redoubt db setup` never touches a pack's tool code.
    build: Callable[[], PackSpec] | None = None
    # What `redoubt evals` measures, by name.
    evals: "Mapping[str, Suite] | None" = None


def discover_packs() -> list[PackDb]:
    """Find packs through installed entry points, sorted by name so the order is stable.

    A pack names itself in its pyproject.toml, so the harness never imports it by name (rule 1
    in CLAUDE.md). A pack that fails to load raises here: skipping it would leave its tables
    and read role missing without saying so.
    """
    packs: list[PackDb] = []
    for entry_point in entry_points(group=ENTRY_POINT_GROUP):
        pack = entry_point.load()
        if not isinstance(pack, PackDb):
            raise TypeError(f"entry point {entry_point.name} is not a PackDb")
        packs.append(pack)
    return sorted(packs, key=lambda pack: pack.name)
