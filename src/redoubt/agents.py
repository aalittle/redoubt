"""Agents and domain packs: the harness knows only these shapes, never a domain.

A pack supplies data and tools for one domain. An agent is a declared specialist built from one
pack's tools. Packs register at startup, and bad declarations stop the harness from starting.
See docs/adr/0005-agents-over-domain-packs.md.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, get_args

from redoubt.approvals import ProposalKind
from redoubt.people import ADD_MEMBER
from redoubt.providers.base import Route
from redoubt.reading import Reader
from redoubt.surface import PackSurface
from redoubt.tools import Tool

AnyTool = Tool[Any]


_AGENT_NAME = re.compile(r"[a-z][a-z0-9_]*")


class RegistryError(ValueError):
    """A pack or agent declaration is invalid."""


@dataclass(frozen=True)
class MemoryType:
    name: str
    shareable: bool = False  # may a member share it across their agents?
    retention_days: int | None = None  # None: keep until deleted


@dataclass(frozen=True)
class RoutingPolicy:
    """Which routes this agent may use, cheapest first. The harness supplies the mechanism."""

    routes: tuple[Route, ...] = ("local",)


@dataclass(frozen=True)
class AgentSpec:
    name: str
    pack: str
    description: str
    instructions: str  # harness-written system text; never member data
    tools: frozenset[str]
    mode: Literal["chat", "batch"] = "chat"
    routing: RoutingPolicy = field(default_factory=RoutingPolicy)
    memory_reads: frozenset[str] = frozenset()
    memory_writes: frozenset[str] = frozenset()
    evals: str | None = None
    temperature: float = 0.3  # the spike measured spend questions at 0
    # Reads the question in code before any model, and builds the SQL from that reading. When
    # set, `redoubt ask` uses it unless the person asks for model-written SQL. ADR 0012.
    reader: Reader | None = None


@dataclass(frozen=True)
class PackSpec:
    name: str
    read_schema: str  # the only schema this pack's generated SQL can see
    migrations_dir: Path | None = None
    tools: Sequence[AnyTool] = ()
    proposal_kinds: Sequence[ProposalKind[Any]] = ()  # every write this pack can propose
    surface: PackSurface | None = None  # what it adds to the web UI
    memory_types: Sequence[MemoryType] = ()
    agents: Sequence[AgentSpec] = ()
    supports_synthetic: bool = False  # may its agents use the API route at all?


class Registry:
    """Every pack, tool, and agent the harness knows about. All checks happen in add_pack."""

    def __init__(self, builtin_tools: Sequence[AnyTool] = ()) -> None:
        self._builtin = {tool.name: tool for tool in builtin_tools}
        self._packs: dict[str, PackSpec] = {}
        self._agents: dict[str, AgentSpec] = {}
        # The harness's own first. No agent is given it: a run gets only its pack's kinds.
        self._kinds: dict[str, ProposalKind[Any]] = {ADD_MEMBER.name: ADD_MEMBER}

    def add_pack(self, pack: PackSpec) -> None:
        if pack.name in self._packs:
            raise RegistryError(f"pack {pack.name} is already registered")

        pack_tools = [tool.name for tool in pack.tools]
        if len(pack_tools) != len(set(pack_tools)):
            raise RegistryError(f"pack {pack.name} declares a tool name twice")
        if clash := set(pack_tools) & set(self._builtin):
            raise RegistryError(f"pack {pack.name} redefines built-in tools: {sorted(clash)}")

        # A proposal is stored with its kind's name only, so two packs can't share one.
        kinds = [kind.name for kind in pack.proposal_kinds]
        if len(kinds) != len(set(kinds)):
            raise RegistryError(f"pack {pack.name} declares a proposal kind twice")
        if clash := set(kinds) & set(self._kinds):
            raise RegistryError(f"pack {pack.name} redefines proposal kinds: {sorted(clash)}")

        memory_types = {memory.name for memory in pack.memory_types}
        read = {name for agent in pack.agents for name in agent.memory_reads}
        if unread := memory_types - read:  # a note nobody reads is kept for nothing
            raise RegistryError(f"pack {pack.name}: no agent reads {sorted(unread)}")
        names = [agent.name for agent in pack.agents]
        if len(names) != len(set(names)):
            raise RegistryError(f"pack {pack.name} declares an agent name twice")
        for agent in pack.agents:
            self._check_agent(agent, pack, set(pack_tools), memory_types)

        # Only store anything once every check has passed.
        self._packs[pack.name] = pack
        self._agents.update({agent.name: agent for agent in pack.agents})
        self._kinds.update({kind.name: kind for kind in pack.proposal_kinds})

    def _check_agent(
        self, agent: AgentSpec, pack: PackSpec, pack_tools: set[str], memory_types: set[str]
    ) -> None:
        where = f"agent {agent.name}"
        if agent.name in self._agents:
            raise RegistryError(f"{where} is already registered by another pack")
        if agent.pack != pack.name:
            raise RegistryError(f"{where} says pack {agent.pack} but is in pack {pack.name}")
        if not _AGENT_NAME.fullmatch(agent.name):  # and so never "*", which stands for the member
            raise RegistryError(f"{where}: an agent's name must be lowercase snake case")
        if unknown := agent.tools - pack_tools - set(self._builtin):
            raise RegistryError(f"{where} uses tools outside its pack: {sorted(unknown)}")
        if unknown := (agent.memory_reads | agent.memory_writes) - memory_types:
            raise RegistryError(f"{where} uses unknown memory types: {sorted(unknown)}")
        # Type hints aren't checked at run time, so "API" would otherwise slip past the check below.
        if not set(agent.routing.routes) <= set(get_args(Route)):
            raise RegistryError(f"{where} has unknown routes: {agent.routing.routes}")
        if "local" not in agent.routing.routes:  # a run must have somewhere to step down to
            raise RegistryError(f"{where} must allow the local route")
        if agent.mode not in ("chat", "batch"):
            raise RegistryError(f"{where} has unknown mode {agent.mode}")
        if "api" in agent.routing.routes and not pack.supports_synthetic:
            raise RegistryError(f"{where} allows the API route, but its pack has no synthetic data")

    def agent(self, name: str) -> AgentSpec:
        try:
            return self._agents[name]
        except KeyError:
            raise RegistryError(f"unknown agent {name}") from None

    def pack(self, name: str) -> PackSpec:
        try:
            return self._packs[name]
        except KeyError:
            raise RegistryError(f"unknown pack {name}") from None

    @property
    def proposal_kinds(self) -> dict[str, ProposalKind[Any]]:
        return dict(self._kinds)

    def tools_for(self, agent: AgentSpec) -> dict[str, AnyTool]:
        """Exactly the tools this agent may call. Anything else does not exist for its run."""
        available = {**self._builtin, **{t.name: t for t in self.pack(agent.pack).tools}}
        return {name: available[name] for name in sorted(agent.tools)}
