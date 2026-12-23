"""Which model answers, checked before every call. docs/technical-design.md sections 4 and 10.

The order is cloud, local model, rules, and a run only ever moves down it. The cloud model is used
only when the person asked for it on this question and every condition holds.
"""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

import psycopg
from psycopg.rows import TupleRow

from redoubt.agents import AgentSpec
from redoubt.db.errors import describe
from redoubt.loop import AccessError
from redoubt.providers.base import ModelProvider, Usage
from redoubt.tools import ToolContext
from redoubt.trace import Blocked, BudgetEvent, RouteEvent, TraceWriter

Connection = psycopg.Connection[TupleRow]
CappedRoute = Literal["local", "api"]
Scope = Literal["session", "month"]
WARN_AT = 80  # percent


@dataclass(frozen=True)
class Caps:
    session: int | None  # None: no cap
    month: int | None


# The local model costs no money, but it costs time and battery.
DEFAULT_CAPS: dict[CappedRoute, Caps] = {
    "api": Caps(session=20_000, month=200_000),
    "local": Caps(session=100_000, month=None),
}

REFUSALS = {
    "agent": "this agent may not use the cloud model",
    "no_key": "COHERE_API_KEY is not set",
    "opt_in=false": "you have not turned it on with `redoubt cloud on`",
    "data_origin=real": "this household has real data, which never goes to a cloud model",
}


@dataclass(frozen=True)
class Used:
    scope: Scope
    used: int
    cap: int | None

    @property
    def percent(self) -> float:
        if self.cap is None:
            return 0.0
        return 100.0 if self.cap == 0 else 100 * self.used / self.cap


def usage(conn: Connection, membership_id: object, session_id: object, route: str) -> list[Used]:
    """What this member has used on this route, in this session and this calendar month (UTC)."""
    row = conn.execute(
        "select coalesce(sum(tokens_in::bigint + tokens_out)"
        "   filter (where session_id = %(session)s), 0)::bigint,"
        " coalesce(sum(tokens_in::bigint + tokens_out) filter (where"
        "   at >= date_trunc('month', now() at time zone 'utc') at time zone 'utc'), 0)::bigint"
        " from budget_ledger where membership_id = %(member)s and route = %(route)s",
        {"session": session_id, "member": membership_id, "route": route},
    ).fetchone()
    assert row is not None  # an aggregate always gives a row
    default = DEFAULT_CAPS["api" if route == "api" else "local"]
    caps = conn.execute(
        "select session_tokens, month_tokens from budget_cap"
        " where membership_id = %s and route = %s",
        (membership_id, route),
    ).fetchone() or (None, None)
    return [
        Used("session", row[0], default.session if caps[0] is None else caps[0]),
        Used("month", row[1], default.month if caps[1] is None else caps[1]),
    ]


@contextmanager
def _database(doing: str) -> Generator[None]:
    """A cap that can't be read is not room to spare: it ends the run."""
    try:
        yield
    except psycopg.Error as error:
        raise AccessError(f"could not {doing}: {describe(error)}") from error


class Router:
    """One run's choice of model. Make a new one for each run."""

    def __init__(
        self,
        conn: Connection,
        agent: AgentSpec,
        context: ToolContext,
        trace: TraceWriter,
        local: ModelProvider,
        api: ModelProvider | None = None,
        *,
        use_api: bool = False,
    ) -> None:
        if local.route != "local" or (api is not None and api.route != "api"):
            raise ValueError("a provider was given for the wrong route")
        self._conn = conn
        self._agent = agent
        self._context = context
        self._trace = trace
        self._local = local
        self._api = api
        self._try_api = use_api
        self._reason = "agent_default"
        self._left_api: str | None = None  # why, until it is known what comes next
        self._route = ""  # the last one traced
        self._warned: set[tuple[str, Scope]] = set()
        self.notices: list[str] = []
        self.rules_only = False

    def choose(self) -> ModelProvider | None:
        """The model for the next call, or None when only rules are left."""
        with _database("check the token budget"):
            if self._try_api:
                refusal = self._api_refusal()
                if refusal is not None:
                    self._trace.emit(Blocked, what="cloud", detail=refusal)
                    self._leave_api(f"api_disabled:{refusal}", REFUSALS[refusal])
                elif not self._has_room("api"):
                    self._leave_api("degraded:api_budget_exhausted", "its token budget is used up")
                else:
                    assert self._api is not None  # no provider is the "no_key" refusal
                    return self._go(self._api, "asked_for")
            if self._has_room("local"):
                self._say_left("Using the local model.")
                return self._go(self._local, self._reason)
        self._say_left("The local model's budget is used up too.")
        self._only_rules("degraded:local_budget_exhausted")
        return None

    def used(self, provider: ModelProvider, usage: Usage) -> None:
        context = self._context
        with _database("record the tokens used"):
            self._conn.execute(
                "insert into budget_ledger"
                " (membership_id, session_id, run_id, agent, route, tokens_in, tokens_out)"
                " values (%s, %s, %s, %s, %s, %s, %s)",
                (
                    context.membership_id,
                    context.session_id,
                    context.run_id,
                    context.agent,
                    provider.route,
                    usage.tokens_in,
                    usage.tokens_out,
                ),
            )

    def failed(self, provider: ModelProvider) -> bool:
        """The provider could not answer. True if another model takes over."""
        if provider.route == "api":
            self._leave_api("degraded:api_failed", "the request failed")
            return True
        self._only_rules("degraded:local_failed")
        return False

    def _api_refusal(self) -> str | None:
        """Read again for every call. An import can make the household real while a run is going."""
        if "api" not in self._agent.routing.routes:
            return "agent"
        if self._api is None:
            return "no_key"
        row = self._conn.execute(
            "select m.api_opt_in, h.data_origin from membership m"
            " join household h on h.id = m.household_id where m.id = %s",
            (self._context.membership_id,),
        ).fetchone()
        if row is None or row[0] is not True:
            return "opt_in=false"
        return None if row[1] == "synthetic" else "data_origin=real"

    def _has_room(self, route: CappedRoute) -> bool:
        room = True
        context = self._context
        for item in usage(self._conn, context.membership_id, context.session_id, route):
            if item.cap is None or item.percent < WARN_AT:
                continue
            full = item.used >= item.cap
            if full or (route, item.scope) not in self._warned:
                self._trace.emit(
                    BudgetEvent,
                    scope=item.scope,
                    route=route,
                    used=item.used,
                    cap=item.cap,
                    pct=round(item.percent, 1),
                    action="degrade" if full else "warn",
                )
            if not full and (route, item.scope) not in self._warned:
                self.notices.append(
                    f"{item.percent:.0f}% of this {item.scope}'s {_NAMES[route]} tokens are used."
                )
            self._warned.add((route, item.scope))
            room = room and not full
        return room

    def _go(self, provider: ModelProvider, reason: str) -> ModelProvider:
        if self._route != provider.route:
            self._trace.emit(
                RouteEvent, route=provider.route, provider=provider.name, reason=reason
            )
            self._route = provider.route
        return provider

    def _leave_api(self, reason: str, why: str) -> None:
        self._try_api = False
        self._reason = reason
        self._left_api = f"The cloud model is not used: {why}."

    def _say_left(self, then: str) -> None:
        if self._left_api is not None:
            self.notices.append(f"{self._left_api} {then}")
            self._left_api = None

    def _only_rules(self, reason: str) -> None:
        self.rules_only = True
        self._trace.emit(RouteEvent, route="rules", provider="rules", reason=reason)


_NAMES: dict[CappedRoute, str] = {"local": "local model", "api": "cloud model"}
