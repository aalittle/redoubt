"""Sessions: one member, using one surface, until they stop for a while.

Each terminal command is its own process, so a session lives in the database: a command joins the
one already open. See docs/technical-design.md section 10. The web page's cookie is a different
thing. It says which profile a browser picked (`api/session.py`).
"""

from typing import Literal
from uuid import UUID

import psycopg
from psycopg import errors
from psycopg.rows import TupleRow

Connection = psycopg.Connection[TupleRow]
Surface = Literal["cli", "web"]

IDLE_AFTER = "30 minutes"
OUT_OF_DATE = "the database is from an older version of Redoubt; run `redoubt db setup`"


class SessionError(Exception):
    """No session could be opened. The message is safe to show."""


def open_session(conn: Connection, membership_id: UUID, surface: Surface) -> UUID:
    """The member's open session on this surface, or a new one if they have none in use."""
    try:
        with conn.transaction():
            # Two commands at once take turns, so they join one session and don't make two. Not a
            # plain `for update`: that would also wait for an import, which refers to its member.
            conn.execute(
                "select 1 from membership where id = %s for no key update", (membership_id,)
            )
            conn.execute(
                "with idle as (update session set ended_at = now()"
                "  where membership_id = %s and surface = %s and ended_at is null"
                "  and last_used_at <= now() - %s::interval returning id)"
                " update capability_token set revoked_at = now()"
                " where revoked_at is null and session_id in (select id from idle)",
                (membership_id, surface, IDLE_AFTER),
            )
            row = conn.execute(
                "update session set last_used_at = now() where id = ("
                "  select id from session where membership_id = %s and surface = %s"
                "  and ended_at is null order by last_used_at desc limit 1) returning id",
                (membership_id, surface),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "insert into session (membership_id, surface) values (%s, %s) returning id",
                    (membership_id, surface),
                ).fetchone()
    except errors.UndefinedColumn as error:
        raise SessionError(OUT_OF_DATE) from error
    assert row is not None  # an insert returning a row always gives one
    return row[0]


def end_sessions(conn: Connection, membership_id: UUID) -> tuple[int, int]:
    """End every open session of this member, and revoke their tokens. Returns how many of each."""
    with conn.transaction():
        ended = conn.execute(
            "update session set ended_at = now() where membership_id = %s and ended_at is null",
            (membership_id,),
        ).rowcount
        # By member and not by the sessions just ended, so nothing left over stays valid.
        revoked = conn.execute(
            "update capability_token set revoked_at = now()"
            " where membership_id = %s and revoked_at is null and expires_at > now()",
            (membership_id,),
        ).rowcount
    return ended, revoked
