"""Proposals and approvals: the only path from "something wants to write" to a write.

A proposal is a stored row that says exactly what would be written. Nothing changes until a member
who may decide approves it. Then `approve` runs the pack's apply function, and records the approval
and every changed row, in one transaction. See docs/technical-design.md section 5 and ADR 0014.

The harness knows a proposal only by its `kind`. A pack declares each kind: what its payload looks
like, who may decide it, and the one function that applies it.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, get_args
from uuid import UUID, uuid4

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from redoubt.injection import strip_controls, strip_controls_value
from redoubt.tools import Scope
from redoubt.trace import (
    ApprovalEvent,
    Blocked,
    ErrorEvent,
    ProposalEvent,
    TraceWriter,
    approval_trace_path,
)

EXPIRES_AFTER = "24 hours"

Connection = psycopg.Connection[TupleRow]
Decision = Literal["approved", "rejected"]


class ProposalError(Exception):
    """The proposal was not created. The message is safe to show."""


class _ApplyFailed(Exception):
    """Internal: the apply step raised, as opposed to anything around it. See __cause__."""

    def __init__(self, scope: Scope) -> None:
        super().__init__(scope)
        self.scope = scope


class ApplyError(Exception):
    """An apply function can't do what the payload says. The message is shown to the person."""


@dataclass(frozen=True)
class Change:
    """One row an apply function wrote, for the write log. `before` is None for a new row."""

    table: str
    row_id: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None


@dataclass(frozen=True)
class ApplyContext:
    """Facts from the database, not from the payload. An apply function that writes one member's
    own data must aim it at `proposed_by`, never at an id the payload supplies."""

    proposal_id: UUID
    proposed_by: UUID
    decided_by: UUID


@dataclass(frozen=True)
class ProposalKind[PayloadT: BaseModel]:
    """One kind of write. `scope` decides who may approve: "household" means any owner,
    "membership" means only the member who proposed it."""

    name: str
    payload_model: type[PayloadT]
    scope: Scope
    apply: Callable[[Connection, ApplyContext, PayloadT], Sequence[Change]]

    def __post_init__(self) -> None:
        # Type hints are not checked at run time. An unknown scope must not fall through a rule.
        if self.scope not in get_args(Scope):
            raise ValueError(f"proposal kind {self.name}: scope must be one of {get_args(Scope)}")
        # Pydantic drops unknown fields by default, so a payload could carry something the person
        # is shown nothing about. Forbidding them refuses it instead.
        if self.payload_model.model_config.get("extra") != "forbid":
            raise ValueError(f"proposal kind {self.name}: payload_model must set extra='forbid'")


Kinds = Mapping[str, ProposalKind[Any]]


@dataclass(frozen=True)
class PendingProposal:
    id: UUID
    kind: str
    payload: dict[str, Any]
    reason: str
    by_model: bool  # the reason is the model's words, so the card must say so
    source: str
    proposed_by: str
    affected_rows: int | None
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class Outcome:
    """What one decision did.

    done: applied, or rejected. already: that decision was made earlier, so nothing happened.
    refused: not allowed, or no longer pending. failed: the apply failed and nothing changed.
    """

    status: Literal["done", "already", "refused", "failed"]
    message: str
    changes: int = 0


@dataclass(frozen=True)
class _Row:
    id: UUID
    kind: str
    payload: dict[str, Any]
    proposed_by: UUID
    status: str
    expired: bool


def _role(conn: Connection, membership_id: UUID) -> str | None:
    row = conn.execute("select role from membership where id = %s", (membership_id,)).fetchone()
    return None if row is None else str(row[0])


def _may_decide(kind: ProposalKind[Any], role: str | None, member: UUID, proposer: UUID) -> bool:
    """`role` is None for someone who is not a member, which matches neither rule."""
    if kind.scope == "membership":
        return member == proposer
    return role == "owner"


def create_proposal(
    conn: Connection,
    kinds: Kinds,
    trace: TraceWriter,
    *,
    kind: str,
    payload: Mapping[str, Any],
    reason: str,
    proposed_by: UUID,
    source: str,
    affected_rows: int | None = None,
) -> UUID:
    """Store a proposal raised by a person's command or a job. Nothing is written but the proposal.

    There is no run id parameter on purpose: a proposal from an agent run needs a capability token,
    and those are not built. `source` names the command or job, such as "categorize".
    """

    def refuse(why: str, traced: str | None = None) -> ProposalError:
        detail = f"create {kind} by {proposed_by}: {traced or why}"
        trace.emit(Blocked, what="proposal", detail=detail)
        return ProposalError(why)

    known = kinds.get(kind)
    if known is None:
        raise refuse(f"no installed pack declares the proposal kind {kind!r}")
    if not _may_decide(known, _role(conn, proposed_by), proposed_by, proposed_by):
        raise refuse("only an owner may propose a change to household data")
    # Strip before storing, so the text a person approves is the text that is applied.
    try:
        checked = known.payload_model.model_validate(strip_controls_value(dict(payload)))
    except ValueError as error:  # pydantic's ValidationError is a ValueError
        # The error quotes the payload, which for a member's own data stays out of the trace.
        why = f"the payload is not a valid {kind}: {error}"
        private = known.scope == "membership"
        raise refuse(why, traced="invalid payload" if private else None) from None
    stored = checked.model_dump(mode="json")
    clean_reason = strip_controls(reason)

    proposal_id = uuid4()
    with conn.transaction():
        conn.execute(
            "insert into proposal"
            " (id, proposed_by, agent, kind, payload, reason, affected_rows, expires_at)"
            " values (%s, %s, %s, %s, %s, %s, %s, now() + %s::interval)",
            (
                proposal_id,
                proposed_by,
                source,
                kind,
                Jsonb(stored),
                clean_reason,
                affected_rows,
                EXPIRES_AFTER,
            ),
        )
        # Inside the transaction: if the trace can't be written, the proposal is not stored.
        trace.emit(
            ProposalEvent,
            proposal_id=proposal_id,
            kind=kind,
            payload=stored,
            reason=clean_reason,
        )
    return proposal_id


def list_pending(conn: Connection, kinds: Kinds, member: UUID) -> list[PendingProposal]:
    """Pending proposals this member may see, oldest first.

    Household proposals are visible to every member. A member's own (memory) are visible to that
    member only, owners included, and so is any kind no installed pack declares.
    """
    if _role(conn, member) is None:
        return []
    rows = conn.execute(
        "select p.id, p.kind, p.payload, p.reason, p.run_id is not null, p.agent, u.display_name,"
        " p.affected_rows, p.created_at, p.expires_at, p.proposed_by"
        " from proposal p join membership m on m.id = p.proposed_by"
        " join app_user u on u.id = m.user_id"
        " where p.status = 'pending' and p.expires_at > now()"
        " order by p.created_at, p.id"
    ).fetchall()
    visible: list[PendingProposal] = []
    for row in rows:
        kind = kinds.get(row[1])
        if row[10] == member or (kind is not None and kind.scope == "household"):
            visible.append(PendingProposal(*row[:10]))
    return visible


def approve(
    conn: Connection,
    kinds: Kinds,
    proposal_id: UUID,
    decided_by: UUID,
    trace_root: Path,
    note: str | None = None,
) -> Outcome:
    """Apply one proposal, if this member may. All of it happens, or none of it."""
    return _decide(conn, kinds, proposal_id, decided_by, trace_root, "approved", note)


def reject(
    conn: Connection,
    kinds: Kinds,
    proposal_id: UUID,
    decided_by: UUID,
    trace_root: Path,
    note: str | None = None,
) -> Outcome:
    """Close one proposal without applying it. The same members may reject as may approve."""
    return _decide(conn, kinds, proposal_id, decided_by, trace_root, "rejected", note)


def _decide(
    conn: Connection,
    kinds: Kinds,
    proposal_id: UUID,
    decided_by: UUID,
    trace_root: Path,
    decision: Decision,
    note: str | None,
) -> Outcome:
    # Inside someone else's transaction, `conn.transaction()` is only a savepoint. We would report
    # "applied" and the caller could still roll it back.
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("a decision needs a connection with no open transaction")

    with conn.transaction():
        found = conn.execute("select run_id from proposal where id = %s", (proposal_id,)).fetchone()
    run_id = found[0] if found is not None and found[0] is not None else proposal_id
    path = approval_trace_path(trace_root, proposal_id, datetime.now(UTC).date())
    with TraceWriter(path, run_id) as trace:  # no trace, no decision: this raises before any write
        try:
            with conn.transaction():
                return _decide_locked(conn, kinds, proposal_id, decided_by, decision, note, trace)
        except Exception as exc:
            # If it was the trace that failed, this raises again: nothing written, still pending.
            return _record_failure(conn, proposal_id, decided_by, decision, exc, trace)


def _decide_locked(
    conn: Connection,
    kinds: Kinds,
    proposal_id: UUID,
    decided_by: UUID,
    decision: Decision,
    note: str | None,
    trace: TraceWriter,
) -> Outcome:
    """Runs inside one transaction. Returning commits it; raising undoes all of it."""

    def refuse(why: str, shown: str | None = None) -> Outcome:
        detail = f"{decision} {proposal_id} by {decided_by}: {why}"
        trace.emit(Blocked, what="proposal", detail=detail)
        return Outcome("refused", shown or why)

    # FOR UPDATE makes a second decision on this proposal wait here until the first has finished,
    # so it sees the final status. clock_timestamp() rather than now(), which is when the
    # transaction started: a proposal can expire while we wait for the lock.
    found = conn.execute(
        "select id, kind, payload, proposed_by, status, expires_at <= clock_timestamp()"
        " from proposal where id = %s for update",
        (proposal_id,),
    ).fetchone()
    if found is None:
        return refuse("no such proposal")
    row = _Row(*found)
    kind = kinds.get(row.kind)
    if kind is None:
        return refuse(f"no installed pack declares the proposal kind {row.kind!r}")
    # The role as it is now, not as it was when the proposal was made or the session began.
    if not _may_decide(kind, _role(conn, decided_by), decided_by, row.proposed_by):
        if kind.scope == "membership":  # don't confirm that another member's proposal exists
            return refuse("not this member's own proposal", shown="no such proposal")
        return refuse("only an owner may decide a change to household data")

    finished_as = "applied" if decision == "approved" else "rejected"
    if row.status == finished_as:
        trace.emit(Blocked, what="proposal", detail=f"{proposal_id} is already {row.status}")
        return Outcome("already", f"already {row.status}; nothing to do")
    if row.status != "pending":
        return refuse(f"the proposal is {row.status}, not pending")
    if row.expired:
        _set_status(conn, proposal_id, "expired")
        return refuse("the proposal has expired; make a new one")

    approval = conn.execute(
        "insert into approval (proposal_id, decided_by, decision, note)"
        " values (%s, %s, %s, %s) returning id",
        (proposal_id, decided_by, decision, None if note is None else strip_controls(note)),
    ).fetchone()
    assert approval is not None
    changed = 0
    if decision == "approved":
        context = ApplyContext(proposal_id, row.proposed_by, decided_by)
        try:
            changed = _apply(conn, kind, context, row.payload, approval[0])
        except Exception as exc:
            raise _ApplyFailed(kind.scope) from exc
    _set_status(conn, proposal_id, finished_as)
    # Last, and still inside the transaction: a decision that can't be traced is undone.
    trace.emit(
        ApprovalEvent,
        proposal_id=proposal_id,
        decision=decision,
        decided_by=decided_by,
        applied=decision == "approved",
    )
    return Outcome("done", finished_as, changed)


def _set_status(conn: Connection, proposal_id: UUID, status: str) -> None:
    conn.execute("update proposal set status = %s where id = %s", (status, proposal_id))


def _apply(
    conn: Connection,
    kind: ProposalKind[Any],
    context: ApplyContext,
    stored_payload: dict[str, Any],
    approval_id: UUID,
) -> int:
    """Run the pack's apply function and log every row it says it wrote."""
    changes = kind.apply(conn, context, kind.payload_model.model_validate(stored_payload))
    if not changes:  # an apply that reports nothing would leave a write out of the log
        raise ApplyError("the change would not alter anything")
    for change in changes:
        conn.execute(
            "insert into write_log (proposal_id, approval_id, applied_by, target_table, target_id,"
            " before, after) values (%s, %s, %s, %s, %s, %s, %s)",
            (
                context.proposal_id,
                approval_id,
                context.decided_by,
                change.table,
                change.row_id,
                None if change.before is None else Jsonb(change.before),
                None if change.after is None else Jsonb(change.after),
            ),
        )
    return len(changes)


def _record_failure(
    conn: Connection,
    proposal_id: UUID,
    decided_by: UUID,
    decision: Decision,
    exc: Exception,
    trace: TraceWriter,
) -> Outcome:
    """The transaction has rolled back, so nothing was written. Record why.

    Only a failed apply closes the proposal. Any other error, such as a lost connection, says
    nothing about the proposal and may have come before the permission check, so it stays pending.
    """
    apply_failed = isinstance(exc, _ApplyFailed)
    cause = exc.__cause__ if isinstance(exc, _ApplyFailed) and exc.__cause__ else exc
    # A database error can quote the data it choked on. For a member's own data that must not
    # reach the trace (rule 11), so only the error's type is kept.
    household = isinstance(exc, _ApplyFailed) and exc.scope == "household"
    detail = repr(cause) if household else type(cause).__name__
    trace.emit(ErrorEvent, where=f"{decision} proposal", message=detail, recoverable=False)
    trace.emit(
        ApprovalEvent,
        proposal_id=proposal_id,
        decision=decision,
        decided_by=decided_by,
        applied=False,
    )
    if conn.closed:
        # The connection may have died during the commit, so the write may have gone through.
        return Outcome(
            "failed", "the database connection was lost; check whether the proposal is still listed"
        )
    why = str(cause) if isinstance(cause, ApplyError) else f"internal error: {type(cause).__name__}"
    if not apply_failed:
        return Outcome("failed", f"{why}. Nothing was changed; the proposal is still pending.")
    with conn.transaction():
        # Only from pending: another decision may have finished in between.
        conn.execute(
            "update proposal set status = 'failed' where id = %s and status = 'pending'",
            (proposal_id,),
        )
    return Outcome("failed", f"{why}. Nothing was changed.")
