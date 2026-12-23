"""What one agent run may do, from its start to its end.

Mints the run's tokens, checks one before every tool call, stores what the run proposes, and
revokes the tokens when it ends. The loop calls these and knows nothing about tokens or the
database.
"""

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

import psycopg

from redoubt.agents import AnyTool
from redoubt.approvals import AgentRun, Kinds, create_proposal
from redoubt.capabilities import EXPIRED, Connection, Token, check, mint, renew, revoke, token_key
from redoubt.db.errors import LOST_WHILE_SAVING, describe, is_lost
from redoubt.loop import AccessError, Decision
from redoubt.tools import Proposal, ToolContext
from redoubt.trace import CapabilityToken, TraceWriter


@contextmanager
def _database(doing: str, *, saves: bool = False) -> Generator[None]:
    """A failed check is not a "no", and not a "yes" either: it ends the run."""
    try:
        yield
    except psycopg.Error as error:
        why = LOST_WHILE_SAVING if saves and is_lost(error) else describe(error)
        raise AccessError(f"could not {doing}: {why}") from error


class RunAccess:
    """One run's tokens. Make a new one for each run."""

    def __init__(
        self,
        conn: Connection,
        master_key: bytes,
        kinds: Kinds,
        context: ToolContext,
        tools: Mapping[str, AnyTool],
        trace: TraceWriter,
    ) -> None:
        self._conn = conn
        self._key = token_key(master_key)
        self._kinds = kinds
        self._context = context
        self._tools = tools
        self._trace = trace
        self._tokens: dict[str, Token] = {}
        self._issued: list[tuple[AnyTool, Token]] = []

    def begin(self, trace_path: Path) -> None:
        """Record the run, and mint one token for each tool this member may use."""
        with _database("start the run"):
            self._conn.execute(
                "insert into run (id, session_id, agent, trace_path) values (%s, %s, %s, %s)",
                (
                    self._context.run_id,
                    self._context.session_id,
                    self._context.agent,
                    str(trace_path),
                ),
            )
            for tool in self._tools.values():
                token = mint(self._conn, self._key, self._context, tool)
                if token is None:
                    self._emit("withheld", tool, None)
                else:
                    self._keep("issued", tool, token)

    def authorize(self, tool: AnyTool, context: ToolContext) -> Decision:
        with _database("check permission"):
            result = check(self._conn, self._key, self._text(tool), context, tool)
            if result.reason == EXPIRED and self._renew(tool, context):
                result = check(self._conn, self._key, self._text(tool), context, tool)
        jti = None if result.jti is None else str(result.jti)
        return Decision(result.allowed, result.reason, jti)

    def store(self, tool: AnyTool, proposal: Proposal, context: ToolContext) -> UUID:
        """Store a proposal the run made. `create_proposal` checks the token again, itself."""
        with _database("store the proposal", saves=True):
            return create_proposal(
                self._conn,
                self._kinds,
                self._trace,
                kind=proposal.kind,
                payload=proposal.payload,
                reason=proposal.reason,
                proposed_by=context.membership_id,
                source=context.agent,
                affected_rows=proposal.affected_rows,
                run=AgentRun(context, tool, self._text(tool), self._key),
            )

    def end(self, stop_reason: str, tokens_in: int, tokens_out: int) -> None:
        """Revoke this run's tokens, so none outlives it."""
        with _database("revoke the run's tokens"):
            revoke(self._conn, [token.jti for _, token in self._issued])
            for tool, token in self._issued:
                self._emit("revoked", tool, token)
            self._conn.execute(
                "update run set ended_at = now(), stop_reason = %s, tokens_in = %s,"
                " tokens_out = %s where id = %s",
                (stop_reason, tokens_in, tokens_out, self._context.run_id),
            )

    def _text(self, tool: AnyTool) -> str | None:
        token = self._tokens.get(tool.name)
        return None if token is None else token.text

    def _renew(self, tool: AnyTool, context: ToolContext) -> bool:
        token = renew(self._conn, self._key, self._tokens[tool.name].text, context, tool)
        if token is None:
            return False
        self._keep("renewed", tool, token)
        return True

    def _keep(self, action: str, tool: AnyTool, token: Token) -> None:
        # Remembered first: if the trace can't be written, `end` must still revoke this one.
        self._issued.append((tool, token))
        self._emit(action, tool, token)
        self._tokens[tool.name] = token

    def _emit(self, action: str, tool: AnyTool, token: Token | None) -> None:
        self._trace.emit(
            CapabilityToken,
            action=action,
            tool=tool.name,
            effect=tool.effect,
            jti=None if token is None else token.jti,
        )
