"""When a member last looked, so that a screen can start with what changed since.

Looking again soon is the same visit. Otherwise a reload would answer "nothing", because the last
look was a moment ago. See docs/adr/0035-since-you-last-looked.md.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow

from redoubt.sessions import IDLE_AFTER


@dataclass(frozen=True)
class Visit:
    since: datetime | None  # when they last looked before this visit; None on the first one
    started: datetime


def look(conn: psycopg.Connection[TupleRow], member: UUID) -> Visit:
    """Note that this member is looking now, and return the visit this belongs to."""
    row = conn.execute(
        "insert into visit (membership_id) values (%(member)s)"
        " on conflict (membership_id) do update set"
        " since = case when visit.seen_at <= now() - %(away)s::interval"
        "  then visit.seen_at else visit.since end,"
        " started_at = case when visit.seen_at <= now() - %(away)s::interval"
        "  then now() else visit.started_at end,"
        " seen_at = now()"
        " returning since, started_at",
        {"member": member, "away": IDLE_AFTER},
    ).fetchone()
    assert row is not None  # an upsert always gives one
    return Visit(*row)
