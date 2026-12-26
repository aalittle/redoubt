"""Taking one signature back: every row returns to what the write log says it was before.

It is an approval of its own, in one transaction (docs/adr/0058-taking-a-signature-back.md). A row
that changed since is named, and then nothing is undone.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow
from pydantic import BaseModel, ConfigDict

from household_finance.locks import hold_rows
from household_finance.store_matches import stores_now
from redoubt.approvals import ApplyContext, ApplyError, Change
from redoubt.surface import LastSigned

Connection = psycopg.Connection[TupleRow]
SIGN, TAKE_BACK = "sign_letter", "take_signature_back"


class TakeBack(BaseModel):
    model_config = ConfigDict(extra="forbid")
    signature: UUID


@dataclass(frozen=True)
class _Logged:
    table: str
    row_id: str
    before: dict[str, Any] | None
    after: dict[str, Any]


_STANDS = (
    " p.kind = %(sign)s and p.status = 'applied' and not exists (select 1 from proposal t"
    " where t.kind = %(back)s and t.status = 'applied'"
    " and t.payload ->> 'signature' = p.id::text)"
)
_KINDS = {"sign": SIGN, "back": TAKE_BACK}


def last_signed(conn: Connection) -> LastSigned | None:
    row = conn.execute(
        "select p.id, a.decided_at, u.display_name,"
        " (select count(*) from write_log w where w.proposal_id = p.id)"
        " from proposal p join approval a on a.proposal_id = p.id"
        " join membership m on m.id = a.decided_by join app_user u on u.id = m.user_id"
        f" where {_STANDS} order by a.decided_at desc, p.id limit 1".encode(),
        _KINDS,
    ).fetchone()
    return None if row is None else LastSigned(*row)


def _logged(conn: Connection, signature: UUID) -> list[_Logged]:
    rows = conn.execute(
        "select target_table, target_id, before, after from write_log where proposal_id = %s"
        " order by target_table, target_id",
        (signature,),
    ).fetchall()
    return [_Logged(*row) for row in rows]


def _drop_what_rests_on(conn: Connection, txns: Sequence[UUID]) -> None:
    """Other rows of these stores may be suggested the same category only because of what is taken
    back now. The next look finds what still holds."""
    rows = conn.execute(
        "select distinct norm_description from txn where id = any(%s)", (list(txns),)
    ).fetchall()
    written = {str(row[0]) for row in rows}
    ways = [
        way for group in stores_now(conn).spellings.values() if written & {*group} for way in group
    ]
    conn.execute(
        "delete from category_suggestion s using txn t where t.id = s.txn_id"
        " and s.status = 'pending' and s.source = 'store' and t.norm_description = any(%s)",
        (ways,),
    )


def _named(conn: Connection, txn: str) -> str:
    row = conn.execute(
        "select norm_description, posted_on from txn where id = %s", (txn,)
    ).fetchone()
    return "a transaction" if row is None else f"{row[0]} of {row[1].isoformat()}"


def _return_transaction(conn: Connection, signature: UUID, one: _Logged) -> Change:
    row = conn.execute(
        "select c.name, t.category_source, t.superseded_by is null and t.transfer_pair_id is null"
        # Someone can have moved it and moved it back. That is a decision of its own.
        " and not exists (select 1 from write_log w where w.target_table = 'txn'"
        " and w.target_id = t.id::text and jsonb_exists(w.after, 'category')"
        " and w.id > (select max(id) from write_log where proposal_id = %s))"
        " from txn t left join category c on c.id = t.category_id where t.id = %s",
        (signature, one.row_id),
    ).fetchone()
    now = None if row is None else {"category": row[0], "source": row[1]}
    if row is None or now != one.after or not row[2]:
        raise ApplyError(f"{_named(conn, one.row_id)} has changed since, so nothing was taken back")
    before = one.before or {"category": None, "source": None}
    if before["category"] is not None:
        # Only a signature about a row that had one. No page sends that, and what else was stored
        # with it, such as the score, is not in the log.
        raise ApplyError(f"{_named(conn, one.row_id)} had a category before; change it in Review")
    conn.execute(
        "update txn set category_id = null, category_source = null, category_confidence = null"
        " where id = %s",
        (one.row_id,),
    )
    # What it was suggested waits again, so that a guess is back in pencil. The signature closed it
    # in its own transaction, which has one time. One by a rule that is gone does not come back.
    conn.execute(
        "update category_suggestion s set status = 'pending', decided_by = null, decided_at = null"
        " where s.txn_id = %s and s.status in ('approved', 'corrected') and s.decided_at ="
        " (select max(w.applied_at) from write_log w where w.proposal_id = %s)"
        " and (s.rule_id is null or exists"
        " (select 1 from rule r where r.id = s.rule_id and r.removed_at is null))",
        (one.row_id, signature),
    )
    return Change("txn", one.row_id, one.after, before)


def _remove_rule(conn: Connection, one: _Logged) -> Change:
    row = conn.execute(
        "update rule set removed_at = now() where id = %s and removed_at is null returning id",
        (one.row_id,),
    ).fetchone()
    if row is None:
        name = f"the rule for {one.after.get('pattern')}"
        raise ApplyError(f"{name} is not in use any more, so nothing was taken back")
    conn.execute(
        "delete from category_suggestion where rule_id = %s and status = 'pending'", (one.row_id,)
    )
    return Change("rule", one.row_id, one.after, {"removed": True})


def apply_take_back(conn: Connection, context: ApplyContext, payload: TakeBack) -> Sequence[Change]:
    # Held, so that two at once can't both find that it stands.
    conn.execute("select 1 from proposal where id = %s for update", (payload.signature,))
    stands = conn.execute(
        f"select 1 from proposal p where p.id = %(id)s and {_STANDS}".encode(),
        {"id": payload.signature, **_KINDS},
    ).fetchone()
    if stands is None:
        raise ApplyError("there is no such signature to take back")
    logged = _logged(conn, payload.signature)
    txns = [UUID(one.row_id) for one in logged if one.table == "txn"]
    hold_rows(conn, txns)
    _drop_what_rests_on(conn, txns)
    changes: list[Change] = []
    for one in logged:
        if one.table == "rule":
            changes.append(_remove_rule(conn, one))
        elif one.table == "txn":
            changes.append(_return_transaction(conn, payload.signature, one))
        else:
            raise ApplyError(f"a change to {one.table} can't be taken back")
    return changes


def describe_take_back(conn: Connection, payload: TakeBack) -> list[tuple[str, str]]:
    lines: list[tuple[str, str]] = []
    for one in _logged(conn, payload.signature):
        if one.table == "rule":
            lines.append(("Remove the rule", str(one.after.get("pattern"))))
        else:
            lines.append((_named(conn, one.row_id), f"{one.after.get('category')} -> no category"))
    return lines or [("Signature", "there is no such signature")]
