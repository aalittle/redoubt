"""Who is acting. A stand-in for login (ADR 0004): the person says which member they are.

This only answers "who is this?". What that member may do is decided elsewhere, from the database.
"""

from dataclasses import dataclass
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import TupleRow

from redoubt.tools import Role

THE_MEMBER = "*"  # not an agent: the member, looking at everything of their own


class MemberError(Exception):
    """No single member matches. The message is safe to show."""


@dataclass(frozen=True)
class Member:
    id: UUID
    name: str
    role: Role


def as_member(conn: psycopg.Connection[TupleRow], member: UUID, agent: str) -> None:
    """Say who is acting, for row-level security, until this transaction ends. Outside one it would
    be forgotten at once, and every personal row would be hidden."""
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("as_member needs an open transaction")
    conn.execute(
        "select set_config('app.membership_id', %s, true), set_config('app.agent', %s, true)",
        (str(member), agent),
    )


def list_members(conn: psycopg.Connection[TupleRow]) -> list[Member]:
    rows = conn.execute(
        "select m.id, u.display_name, m.role from membership m"
        " join app_user u on u.id = m.user_id order by u.display_name"
    ).fetchall()
    return [Member(row[0], row[1], row[2]) for row in rows]


def find_member(conn: psycopg.Connection[TupleRow], name: str | None) -> Member:
    """The named member. With no name, the only member, or an error if there are several."""
    members = list_members(conn)
    if not members:
        raise MemberError("the household has no members yet; import a file first")
    if name is None:
        if len(members) == 1:
            return members[0]
        raise MemberError(f"say who you are with --as: {', '.join(m.name for m in members)}")
    for member in members:
        if member.name == name:
            return member
    raise MemberError(f"no member named {name!r}")
