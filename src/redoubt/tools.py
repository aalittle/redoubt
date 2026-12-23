"""Tools: what an agent can do, and the rules every call goes through.

A tool cannot write. A tool with side effects declares `propose_write` and its handler can only
return a Proposal; only the approval flow applies one, after a person approves. See
docs/technical-design.md section 3.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from math import inf
from typing import Any, Literal, get_args
from uuid import UUID

from pydantic import BaseModel

from redoubt.messages import FunctionSpec, ToolSpec

Effect = Literal["read", "propose_write", "exec"]
Scope = Literal["household", "membership"]
Role = Literal["owner", "viewer"]
# Why a failed call counts as blocked: the SQL was not allowed, it hit a limit, or the
# sandbox stopped a program.
BlockedBy = Literal["query", "limit", "sandbox"]

_TOOL_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")


class ToolError(Exception):
    """An expected failure, such as a SQL error. Its message goes back to the model once.

    `blocked` says the harness stopped the call, rather than the call being wrong. The trace then
    holds a `blocked` event too. `outage` says nothing was wrong with the call: what it needs, such
    as the database, was not there. The trace then holds an `error`.
    """

    def __init__(
        self, message: str, blocked: BlockedBy | None = None, *, outage: bool = False
    ) -> None:
        super().__init__(message)
        self.blocked = blocked
        self.outage = outage


class ToolContractError(Exception):
    """A handler broke the rules of its declared effect. A bug, so it ends the run."""


@dataclass(frozen=True)
class ToolContext:
    """Who is asking. Handlers get this from the harness and cannot choose a different member."""

    run_id: UUID
    session_id: UUID
    membership_id: UUID
    role: Role
    agent: str
    pack: str
    # How long the run has left. Sync code can't be interrupted, so a slow tool must check this
    # or set its own timeout. The loop fills it in.
    seconds_left: Callable[[], float] = field(default=lambda: inf)


@dataclass(frozen=True)
class Table:
    """Rows to show the person as they came from the source, so an answer never rests on the
    model's retelling. Values are text, as query isolation returns them."""

    columns: tuple[str, ...]
    rows: tuple[tuple[str | None, ...], ...]


@dataclass(frozen=True)
class ToolResult:
    data: dict[str, Any]  # what the model sees
    summary: str = ""
    row_count: int | None = None
    truncated: bool = False
    table: Table | None = None  # what the person sees; never sent to the model


@dataclass(frozen=True)
class Proposal:
    """A write that has not happened. `reason` is the model's words, and is labelled as such."""

    kind: str
    payload: dict[str, Any]
    reason: str
    affected_rows: int | None = None
    id: UUID | None = field(default=None)


@dataclass(frozen=True)
class Tool[ArgsT: BaseModel]:
    """One tool. The model sees only name, description, and the arguments' JSON Schema."""

    name: str
    description: str
    args_model: type[ArgsT]
    effect: Effect
    scope: Scope
    roles: frozenset[Role]
    handler: Callable[[ToolContext, ArgsT], ToolResult | Proposal]
    # True: this tool's arguments are private, such as memory text. The trace keeps a hash only.
    sensitive: bool = False

    def __post_init__(self) -> None:
        # Type hints are not checked at run time, so "write" would otherwise get through.
        if self.effect not in get_args(Effect):
            raise ValueError(f"tool {self.name}: effect must be one of {get_args(Effect)}")
        if not _TOOL_NAME.fullmatch(self.name):
            raise ValueError(f"tool name {self.name!r} must be lowercase snake case")
        if self.scope not in get_args(Scope):
            raise ValueError(f"tool {self.name}: scope must be one of {get_args(Scope)}")
        # A string is iterable too, so check the type before looking inside.
        if not isinstance(self.roles, frozenset) or not self.roles:  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError(f"tool {self.name}: no role can use it")
        if not self.roles <= set(get_args(Role)):
            raise ValueError(f"tool {self.name}: roles must be from {get_args(Role)}")
        if self.effect == "propose_write":
            # What the approval rules need. Declared wrongly, a viewer would get a token for a
            # change they may not propose, or a member's own words would be in the trace.
            if self.scope == "household" and self.roles != frozenset({"owner"}):
                raise ValueError(f"tool {self.name}: only owners may propose household changes")
            if self.scope == "membership" and self.sensitive is not True:
                raise ValueError(f"tool {self.name}: a member's own data must be sensitive")
        # Pydantic drops unknown fields by default, so a model sending membership_id would look
        # like a valid call. Forbidding them makes it a malformed call instead.
        if self.args_model.model_config.get("extra") != "forbid":
            raise ValueError(f"tool {self.name}: args_model must set extra='forbid'")

    def spec(self) -> ToolSpec:
        """The model-visible part. Effect, scope, roles, and handler stay out of the prompt."""
        return ToolSpec(
            function=FunctionSpec(
                name=self.name,
                description=self.description,
                parameters=self.args_model.model_json_schema(),
            )
        )

    def parse(self, raw_arguments: dict[str, Any]) -> ArgsT:
        """Raises pydantic.ValidationError if the model's arguments are invalid."""
        return self.args_model.model_validate(raw_arguments)

    def run(self, context: ToolContext, arguments: ArgsT) -> ToolResult | Proposal:
        """Run the handler and enforce its effect. Kept apart from parse on purpose, so a
        ValidationError inside a handler is a bug in the handler, not the model's mistake."""
        outcome = self.handler(context, arguments)
        if self.effect == "propose_write" and not isinstance(outcome, Proposal):
            raise ToolContractError(f"tool {self.name} must return a Proposal")
        if self.effect != "propose_write" and isinstance(outcome, Proposal):
            raise ToolContractError(f"tool {self.name} has effect {self.effect}: no proposals")
        return outcome
