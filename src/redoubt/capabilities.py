"""Capability tokens: what one agent may do for one member, for the next 15 minutes.

A token is signed, so nobody but this harness can make or change one, and it has a row in the
database, so it can be revoked. The model never sees a token. See docs/technical-design.md
section 5.

    rdbt1.<base64url(claims as JSON)>.<base64url(HMAC-SHA256(key, "rdbt1." + claims))>
"""

import base64
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import TupleRow

from redoubt.signing import derive_key
from redoubt.tools import Tool, ToolContext

Connection = psycopg.Connection[TupleRow]

PREFIX = "rdbt1"
LIFETIME = timedelta(minutes=15)
KEY_LABEL = "redoubt/cap/v1"
EXPIRED = "the token has expired"


@dataclass(frozen=True)
class Token:
    """`text` is the secret: it goes in no trace, no message and no log. `jti` names it."""

    text: str
    jti: UUID

    def __repr__(self) -> str:
        return f"Token({self.jti})"  # an error message that quotes this must not leak the secret


@dataclass(frozen=True)
class Check:
    allowed: bool
    reason: str
    jti: UUID | None = None  # only from a token we signed: anything else is the caller's claim


@dataclass(frozen=True)
class _Claims:
    jti: UUID
    mid: UUID
    sid: UUID
    tool: str
    eff: str
    exp: int


def token_key(master: bytes) -> bytes:
    """A key of its own, so nothing signed for another purpose can pass as a token."""
    return derive_key(master, KEY_LABEL)


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _sign(key: bytes, body: str) -> str:
    return _encode(hmac.new(key, f"{PREFIX}.{body}".encode(), sha256).digest())


def _read(key: bytes, text: str) -> _Claims | None:
    """What the token says, or None if we did not sign exactly this text."""
    parts = text.split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        return None
    _, body, signature = parts
    # Bytes, because compare_digest raises on text that is not ASCII. "replace" for text that
    # can't be encoded at all: it then can't match.
    given = signature.encode(errors="replace")
    if not body.isascii() or not hmac.compare_digest(given, _sign(key, body).encode()):
        return None
    # Only reached for a token we signed, so the shape is ours.
    claims = cast(
        dict[str, Any], json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    )
    return _Claims(
        jti=UUID(claims["jti"]),
        mid=UUID(claims["mid"]),
        sid=UUID(claims["sid"]),
        tool=claims["tool"],
        eff=claims["eff"],
        exp=claims["exp"],
    )


def mint(
    conn: Connection,
    key: bytes,
    context: ToolContext,
    tool: Tool[Any],
    now: datetime | None = None,
) -> Token | None:
    """A token for one tool in this run, which must be recorded and in progress. None if this
    member may not use the tool.

    The caller passes only tools on the agent's own list. The role and the session are read here,
    from the database, because `context` is only what someone said when the run started.
    """
    now = now or datetime.now(UTC)
    issued = int(now.timestamp())
    expires = issued + int(LIFETIME.total_seconds())
    jti = uuid4()
    # The session's row is locked, so one that is ending right now either ends first, and there is
    # no token, or ends after, and revokes this one too.
    stored = conn.execute(
        "insert into capability_token"
        " (jti, run_id, membership_id, session_id, agent, tool, effect, issued_at, expires_at)"
        " select %s, r.id, m.id, s.id, r.agent, %s, %s, to_timestamp(%s), to_timestamp(%s)"
        " from run r join session s on s.id = r.session_id"
        " join membership m on m.id = s.membership_id"
        " where r.id = %s and r.agent = %s and r.ended_at is null"
        " and s.id = %s and s.ended_at is null and m.id = %s and m.role = any(%s)"
        " for share of s",
        (
            jti,
            tool.name,
            tool.effect,
            issued,
            expires,
            context.run_id,
            context.agent,
            context.session_id,
            context.membership_id,
            sorted(tool.roles),
        ),
    ).rowcount
    if stored != 1:
        return None
    claims = {
        "jti": str(jti),
        "mid": str(context.membership_id),
        "sid": str(context.session_id),
        "tool": tool.name,
        "eff": tool.effect,
        "iat": issued,
        "exp": expires,
    }
    body = _encode(json.dumps(claims).encode())
    return Token(f"{PREFIX}.{body}.{_sign(key, body)}", jti)


def check(
    conn: Connection,
    key: bytes,
    token: str | None,
    context: ToolContext,
    tool: Tool[Any],
    now: datetime | None = None,
) -> Check:
    """May this run call this tool now? Every rule must pass, and the reason says which did not.

    Locks the token's row until the caller's transaction ends, so it can't be revoked between this
    check and a write that depends on it. Expiry is looked at last, so EXPIRED means that nothing
    else is wrong.
    """
    if token is None:
        return Check(False, "this run holds no token for the tool")
    claims = _read(key, token)
    if claims is None:
        return Check(False, "the token was not signed by this harness")

    def no(reason: str) -> Check:
        return Check(False, reason, claims.jti)

    row = conn.execute(
        "select t.membership_id, t.session_id, t.agent, t.tool, t.effect,"
        " t.revoked_at is not null, s.ended_at is not null, m.role, t.run_id,"
        " r.ended_at is not null"
        " from capability_token t join session s on s.id = t.session_id"
        " join membership m on m.id = t.membership_id join run r on r.id = t.run_id"
        " where t.jti = %s for share of t",
        (claims.jti,),
    ).fetchone()
    if row is None:
        return no("the token is not in the database")
    member, session, agent, tool_name, effect, revoked, session_over, role, run, run_over = row
    if revoked:
        return no("the token was revoked")
    if session_over:
        return no("the session has ended")
    if run_over:
        return no("the run has ended")
    if (claims.mid, claims.sid, claims.tool, claims.eff) != (member, session, tool_name, effect):
        return no("the token does not match its record")
    if member != context.membership_id:
        return no("the token belongs to another member")
    if session != context.session_id:
        return no("the token belongs to another session")
    if agent != context.agent:
        return no("the token belongs to another agent")
    if run != context.run_id:
        return no("the token belongs to another run")
    if (tool_name, effect) != (tool.name, tool.effect):
        return no("the token is for another tool")
    if role not in tool.roles:  # the role now: it may have changed since the token was made
        return no(f"a {role} may not use this tool")
    if claims.exp <= (now or datetime.now(UTC)).timestamp():
        return no(EXPIRED)
    return Check(True, "valid token", claims.jti)


def renew(
    conn: Connection,
    key: bytes,
    token: str,
    context: ToolContext,
    tool: Tool[Any],
    now: datetime | None = None,
) -> Token | None:
    """A new token in place of one that has only expired. None if anything else is wrong with it,
    so a revoked token, or one from a session that ended, can't come back to life."""
    result = check(conn, key, token, context, tool, now)
    if not result.allowed and result.reason != EXPIRED:
        return None
    return mint(conn, key, context, tool, now)


def revoke(conn: Connection, jtis: list[UUID]) -> None:
    conn.execute(
        "update capability_token set revoked_at = now() where jti = any(%s) and revoked_at is null",
        (jtis,),
    )
