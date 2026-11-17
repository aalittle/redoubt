"""How a domain pack declares its database needs, and how the harness finds packs."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:  # query_isolation imports bootstrap, which imports this module
    from redoubt.agents import PackSpec
    from redoubt.query_isolation import QueryResult

ENTRY_POINT_GROUP = "redoubt.packs"
RUNTIME_ENTRY_POINT_GROUP = "redoubt.pack_runtimes"


@dataclass(frozen=True)
class PackDb:
    name: str
    migrations_dir: Path
    read_role: str  # the only role generated SQL for this pack runs as (ADR 0005 rule 4)
    read_schema: str  # the only schema that role can see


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


@dataclass(frozen=True)
class PackRuntime:
    """What the harness hands a pack when a run starts. See ADR 0012 (pack runtime entry point).

    `run_query` is already bound to the pack's read role and goes through query_isolation, so a
    pack's tools never hold a connection and cannot pick a different role (rule 3 in CLAUDE.md).
    It raises query_isolation.QueryError when the SQL produced no result.
    """

    run_query: "Callable[[str], QueryResult]"
    today: date


type PackRuntimeFactory = Callable[[PackRuntime], PackSpec]  # evaluated lazily, so no cycle


def discover_pack_runtimes() -> list[tuple[PackDb, PackRuntimeFactory]]:
    """Each pack's runtime factory, paired with its PackDb by entry point name.

    A runtime with no matching PackDb raises: its tools would have no read role to run as.
    """
    by_name = {pack.name: pack for pack in discover_packs()}
    found: list[tuple[PackDb, PackRuntimeFactory]] = []
    for entry_point in entry_points(group=RUNTIME_ENTRY_POINT_GROUP):
        factory = entry_point.load()
        if not callable(factory):
            raise TypeError(f"entry point {entry_point.name} is not callable")
        pack = by_name.get(entry_point.name)
        if pack is None:
            raise TypeError(f"pack runtime {entry_point.name} has no {ENTRY_POINT_GROUP} entry")
        found.append((pack, cast("PackRuntimeFactory", factory)))
    return sorted(found, key=lambda item: item[0].name)
