"""What changed the figures since a member last looked: imports, and what was filed, moved or left
out. Counted from the import batches and the write log, which record every change already."""

from collections import defaultdict
from datetime import datetime
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow

from redoubt.surface import Happened

Connection = psycopg.Connection[TupleRow]
NAMED = 3  # categories named in one line

# What a member did in this visit is not news to them. Someone else's always is.
_NEW = "%(seen)s < {at} and ({by} <> %(member)s or {at} < %(started)s)"

IMPORTED = (
    "select a.name, b.imported_by, u.display_name, count(*) from import_batch b"
    " join txn t on t.import_batch = b.id join account a on a.id = t.account_id"
    " join membership m on m.id = b.imported_by join app_user u on u.id = m.user_id"
    f" where {_NEW.format(at='b.imported_at', by='b.imported_by')}"
    " group by 1, 2, 3 order by 1, 3"
)
WRITTEN = (
    "select what, name, applied_by, display_name, count(distinct target_id) from ("
    "select case"
    " when w.target_table = 'category' then 'totals'"
    " when w.after ->> 'in_totals' = 'false' then 'left out'"
    " when w.after ->> 'in_totals' = 'true' then 'counted'"
    " when w.after ->> 'category' is null then 'returned'"
    " when w.before ->> 'category' is null then 'filed' else 'moved' end as what,"
    " coalesce(w.after ->> 'category', '') as name, w.applied_by, u.display_name, w.target_id"
    " from write_log w join membership m on m.id = w.applied_by join app_user u on u.id = m.user_id"
    " where ((w.target_table = 'txn' and jsonb_exists(w.after, 'category'))"
    "  or (w.target_table in ('txn', 'category') and w.after ->> 'in_totals' is not null))"
    f" and {_NEW.format(at='w.applied_at', by='w.applied_by')}"
    ") as changed group by 1, 2, 3, 4 order by 1, 5 desc, 2"
)
ARRIVED = ("1 transaction was", "{} transactions were")
SAID = {  # in this order: (one, several)
    "filed": ("1 transaction was given a category", "{} transactions were given a category"),
    "moved": (
        "1 transaction was moved to another category",
        "{} transactions were moved to another category",
    ),
    "returned": (
        "1 transaction was returned to no category",
        "{} transactions were returned to no category",
    ),
    "left out": ("1 purchase was left out of totals", "{} purchases were left out of totals"),
    "counted": ("1 purchase was counted again", "{} purchases were counted again"),
    "totals": (
        "1 category was left out of totals, or counted again",
        "{} categories were left out of totals, or counted again",
    ),
}


class FinanceNews:
    def since(
        self, conn: Connection, member: UUID, seen: datetime, started: datetime
    ) -> list[Happened]:
        given = {"member": member, "seen": seen, "started": started}
        found = [
            Happened(
                f"{_many(count, *ARRIVED)} imported to {account}",
                f"By {'you' if by == member else name}",
            )
            for account, by, name, count in conn.execute(IMPORTED.encode(), given).fetchall()
        ]
        counts: defaultdict[str, defaultdict[str, int]] = defaultdict(lambda: defaultdict(int))
        people: defaultdict[str, dict[str, None]] = defaultdict(dict)  # a set that keeps its order
        for what, name, by, person, count in conn.execute(WRITTEN.encode(), given).fetchall():
            counts[what][name] += count
            people[what]["you" if by == member else person] = None
        for what, (one, several) in SAID.items():
            if what in counts:
                by_whom = f"By {' and '.join(people[what])}"
                named = _named(counts[what])
                detail = f"{named}. {by_whom}" if named else by_whom
                found.append(Happened(_many(sum(counts[what].values()), one, several), detail))
        return found


def _many(count: int, one: str, several: str) -> str:
    return one if count == 1 else several.format(count)


def _named(counts: dict[str, int]) -> str:
    """`Groceries 9, Dining 6, and 2 more categories`, or nothing if the change has none."""
    ordered = sorted(((n, name) for name, n in counts.items() if name), key=lambda c: (-c[0], c[1]))
    shown = ", ".join(f"{name} {n}" for n, name in ordered[:NAMED])
    left = len(ordered) - NAMED
    if left <= 0:
        return shown
    return f"{shown}, and {_many(left, '1 more category', '{} more categories')}"
