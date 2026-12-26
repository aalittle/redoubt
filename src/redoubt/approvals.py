"""Proposals and approvals: the only path from "something wants to write" to a write.

A proposal is a stored row that says exactly what would be written. Nothing changes until a member
who may decide approves it. Then `approve` runs the pack's apply function, and records the approval
and every changed row, in one transaction. See docs/technical-design.md section 5 and ADR 0014.

The harness knows a proposal only by its `kind`. A pack declares each kind: what its payload looks
like, who may decide it, and the one function that applies it.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Self, get_args
from uuid import UUID, uuid4

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from redoubt.capabilities import check
from redoubt.injection import content_hash, strip_controls, strip_controls_value
from redoubt.members import THE_MEMBER, as_member
from redoubt.tools import Scope, Tool, ToolContext
from redoubt.trace import (
    ApprovalEvent,
    Blocked,
    CapabilityCheck,
    ErrorEvent,
    Notice,
    ProposalEvent,
    TraceWriter,
    approval_trace_path,
)

EXPIRES_AFTER = "24 hours"

Connection = psycopg.Connection[TupleRow]
Decision = Literal["approved", "rejected"]


STILL_PENDING = " Nothing was changed; the proposal is still pending."


class ProposalError(Exception):
    """The proposal was not created. The message is safe to show. `traced` is safe for a trace:
    the message can quote the payload, which may be a member's own data."""

    def __init__(self, message: str, traced: str | None = None) -> None:
        super().__init__(message)
        self.traced = traced or message


@dataclass(frozen=True)
class AgentRun:
    """The run that wants to propose, the tool it used, and its token for that tool."""

    context: ToolContext
    tool: Tool[Any]
    token: str | None
    key: bytes


class _ApplyFailed(Exception):
    """Internal: the apply step raised, as opposed to anything around it. See __cause__."""

    def __init__(self, scope: Scope) -> None:
        super().__init__(scope)
        self.scope = scope


class ApplyError(Exception):
    """An apply function can't do what the payload says. The message is shown to the person."""


class NotNow(ApplyError):
    """It can't be done yet, but the person can change that. The proposal stays pending."""


@dataclass(frozen=True)
class Change:
    """One row an apply function wrote, for the write log. `before` is None for a new row."""

    table: str
    row_id: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None


@dataclass(frozen=True)
class PrepareContext:
    """Who proposes, for a kind that stores something of its own next to the proposal."""

    proposed_by: UUID
    run_id: UUID | None
    trace: TraceWriter


@dataclass(frozen=True)
class ApplyContext:
    """Facts from the database, not from the payload. An apply function that writes one member's
    own data must aim it at `proposed_by`, never at an id the payload supplies."""

    proposal_id: UUID
    proposed_by: UUID
    decided_by: UUID
    trace: TraceWriter


@dataclass(frozen=True)
class ProposalKind[PayloadT: BaseModel]:
    """One kind of write. `scope` decides who may approve: "household" means any owner,
    "membership" means only the member who proposed it."""

    name: str
    payload_model: type[PayloadT]
    scope: Scope
    apply: Callable[[Connection, ApplyContext, PayloadT], Sequence[Change]]
    # Plain (label, value) lines for the card, worked out from the payload and the data as it is
    # now. For a payload that is only ids, such as 400 transactions. Reads only.
    describe: Callable[[Connection, PayloadT], Sequence[tuple[str, str]]] | None = None
    # For a member's own data, which must not be in the proposal. `prepare` puts what was asked for
    # somewhere private and returns the payload to store, such as an id. It runs in the transaction
    # that stores the proposal. `rejected` cleans up after a no.
    prepare: Callable[[Connection, PrepareContext, Mapping[str, Any]], dict[str, Any]] | None = None
    rejected: Callable[[Connection, ApplyContext, PayloadT], None] | None = None

    def __post_init__(self) -> None:
        # Type hints are not checked at run time. An unknown scope must not fall through a rule.
        if self.scope not in get_args(Scope):
            raise ValueError(f"proposal kind {self.name}: scope must be one of {get_args(Scope)}")
        # Pydantic drops unknown fields by default, so a payload could carry something the person
        # is shown nothing about. Forbidding them refuses it instead.
        if self.payload_model.model_config.get("extra") != "forbid":
            raise ValueError(f"proposal kind {self.name}: payload_model must set extra='forbid'")
        # An excluded field is left out of what is stored and shown, but would still be applied.
        hidden = [name for name, info in self.payload_model.model_fields.items() if info.exclude]
        if hidden:
            raise ValueError(f"proposal kind {self.name}: payload fields can't be hidden: {hidden}")
        if (self.prepare or self.rejected) and self.scope != "membership":
            raise ValueError(f"proposal kind {self.name}: only a member's own data is set aside")


Kinds = Mapping[str, ProposalKind[Any]]


class Part(BaseModel):
    """One of the changes in a proposal that holds several."""

    model_config = ConfigDict(extra="forbid")
    kind: str
    payload: dict[str, Any]


def together(name: str, kinds: Sequence[ProposalKind[Any]]) -> ProposalKind[Any]:
    """A kind whose proposal holds one change of each of these, in this order. One approval applies
    them all, in one transaction, or none.

    Each part is checked, applied and described by its own kind, so nothing can be done this way
    that its own kind would refuse. Only for the household's data: a member's own is set aside by
    `prepare`, for one proposal at a time.
    """
    if len(kinds) < 2 or any(kind.scope != "household" or kind.prepare for kind in kinds):
        raise ValueError(f"proposal kind {name}: it needs two or more kinds of household change")
    order = [kind.name for kind in kinds]

    class Together(BaseModel):
        model_config = ConfigDict(extra="forbid")
        parts: list[Part]

        @model_validator(mode="after")
        def each_is_valid(self) -> Self:
            if [part.kind for part in self.parts] != order:
                raise ValueError(f"the changes must be {', '.join(order)}, in that order")
            for kind, part in zip(kinds, self.parts, strict=True):
                # As its own kind would store it. The card shows this, and it is what is applied.
                part.payload = kind.payload_model.model_validate(part.payload).model_dump(
                    mode="json"
                )
            return self

    def valid(payload: Together) -> list[tuple[ProposalKind[Any], Any]]:
        return [
            (kind, kind.payload_model.model_validate(part.payload))
            for kind, part in zip(kinds, payload.parts, strict=True)
        ]

    def apply(conn: Connection, context: ApplyContext, payload: Together) -> Sequence[Change]:
        changes: list[Change] = []
        for kind, part in valid(payload):
            made = kind.apply(conn, context, part)
            if not made:  # as for a proposal of its own: a write must not be left out of the log
                raise ApplyError(f"the change {kind.name} would not alter anything")
            changes += made
        return changes

    def describe(conn: Connection, payload: Together) -> list[tuple[str, str]]:
        lines: list[tuple[str, str]] = []
        for number, (kind, part) in enumerate(valid(payload), 1):
            lines.append((f"Change {number} of {len(kinds)}", kind.name.replace("_", " ")))
            # A payload with lists in it is for `describe` to put into words.
            stored = part.model_dump(mode="json")
            if not any(isinstance(value, list | dict) for value in stored.values()):
                lines += [(field, str(value)) for field, value in stored.items()]
            if kind.describe is not None:
                lines += kind.describe(conn, part)
        return lines

    return ProposalKind(name, Together, "household", apply, describe)


# How a change got into a signature. "before": the person had decided it earlier, and signs without
# pressing anything for it. "chosen": they confirmed or picked it on the page.
How = Literal["before", "chosen"]


class SignedPart(Part):
    """One change in a signature, and how it got there."""

    how: How


class SignedParts(BaseModel):
    """What one signature covers: what is stored, shown, traced and applied."""

    model_config = ConfigDict(extra="forbid")
    parts: list[SignedPart] = Field(min_length=1)


@dataclass(frozen=True)
class Signable:
    """A kind of change that a signature may hold, named by the pack."""

    kind: ProposalKind[Any]
    # What to call one such change when it can't be made: "GREEN GROCER".
    called: Callable[[Connection, Any], str]
    # Raises ApplyError unless a person really had decided this earlier. It runs in the transaction
    # that applies it, after `first` has locked what it reads. None: it can only be chosen.
    decided_before: Callable[[Connection, Any], None] | None = None


def signature(
    name: str,
    holds: Sequence[Signable],
    first: Callable[[Connection, Sequence[Any]], None] | None = None,
) -> ProposalKind[Any]:
    """A kind whose proposal is a list of changes, any number of each of these. One approval applies
    them all, in one transaction, or none. See docs/adr/0057-one-signature.md.

    Each part is checked, applied and described by its own kind. A part says how it got into the
    list, and that is compared with what the database says: what nobody decided is refused, and
    everything else with it.

    `first` gets every part before any is looked at. It takes the locks they need, in one order, so
    that what is checked is still true when it is written.
    """
    allowed = {one.kind.name: one for one in holds}
    if any(one.kind.scope != "household" or one.kind.prepare for one in holds):
        raise ValueError(f"proposal kind {name}: a signature holds only household changes")

    class Signature(SignedParts):
        @model_validator(mode="after")
        def each_is_valid(self) -> Self:
            for part in self.parts:
                one = allowed.get(part.kind)
                if one is None:
                    raise ValueError(f"a signature may not hold {part.kind}")
                part.payload = one.kind.payload_model.model_validate(part.payload).model_dump(
                    mode="json"
                )
            return self

    def valid(payload: Signature) -> list[tuple[Signable, How, Any]]:
        found = [(allowed[part.kind], part) for part in payload.parts]
        return [
            (one, part.how, one.kind.payload_model.model_validate(part.payload))
            for one, part in found
        ]

    def apply(conn: Connection, context: ApplyContext, payload: Signature) -> Sequence[Change]:
        changes: list[Change] = []
        parts = valid(payload)
        if first is not None:
            first(conn, [part for _, _, part in parts])
        for one, how, part in parts:
            try:
                if how == "before":
                    if one.decided_before is None:
                        raise ApplyError("nobody has decided this before")
                    one.decided_before(conn, part)
                made = one.kind.apply(conn, context, part)
                if not made:  # a write must not be left out of the log
                    raise ApplyError("it would not alter anything")
            except ApplyError as error:
                # The same type: NotNow leaves the proposal pending.
                raise type(error)(f"{one.called(conn, part)}: {error}") from None
            changes += made
        return changes

    def describe(conn: Connection, payload: Signature) -> list[tuple[str, str]]:
        lines: list[tuple[str, str]] = []
        for number, (one, how, part) in enumerate(valid(payload), 1):
            got_here = "decided before" if how == "before" else "chosen on the page"
            about = f"{one.kind.name.replace('_', ' ')}, {got_here}"
            lines.append((f"Change {number} of {len(payload.parts)}", about))
            stored = part.model_dump(mode="json")
            if not any(isinstance(value, list | dict) for value in stored.values()):
                lines += [(field, str(value)) for field, value in stored.items()]
            if one.kind.describe is not None:
                lines += one.kind.describe(conn, part)
        return lines

    return ProposalKind(name, Signature, "household", apply, describe)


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
    summary: tuple[tuple[str, str], ...] = ()
    personal: bool = False  # the member's own, so they decide it whatever their role


@dataclass(frozen=True)
class DecidedProposal:
    """A proposal someone approved or rejected. `changes` is how many rows the write log holds."""

    id: UUID
    kind: str
    source: str
    decision: Decision
    decided_by: str
    decided_at: datetime
    changes: int


@dataclass(frozen=True)
class Outcome:
    """What one decision did.

    done: applied, or rejected. already: that decision was made earlier, so nothing happened.
    refused: not allowed, or no longer pending. failed: the apply failed and nothing changed.
    """

    status: Literal["done", "already", "refused", "failed"]
    message: str
    changes: int = 0
    unsure: bool = False  # the connection went, so it may have been saved after all


@dataclass(frozen=True)
class _Row:
    id: UUID
    kind: str
    payload: dict[str, Any]
    proposed_by: UUID
    status: str
    expired: bool
    affected_rows: int | None


def _require_idle(conn: Connection) -> None:
    """Inside someone else's transaction, `conn.transaction()` is only a savepoint. We would report
    and trace something as done, and the caller could still roll it back."""
    if conn.closed:  # its status is then "unknown", which is no bug of the caller's
        raise psycopg.OperationalError("the connection is closed")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("proposals need a connection with no open transaction")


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
    run: AgentRun | None = None,
    proposal_id: UUID | None = None,
) -> UUID:
    """Store a proposal. Nothing is written but the proposal.

    `source` names the command, the job such as "categorize", or the agent. An agent's proposal
    must come with its `run`: the token is checked here, in the transaction that stores the
    proposal, whatever the caller checked before.

    `affected_rows` is a promise, not an estimate: it is on the card, and an apply that changes a
    different number of rows is undone.

    `proposal_id` is for a caller that has to find the proposal again if the reply is lost. One
    that exists already is refused.
    """
    _require_idle(conn)
    known = kinds.get(kind)
    private = known is None or known.scope != "household"
    if run is not None:
        private = private or run.tool.sensitive
        # Checked before anything is traced or stored. The tool's declaration decides what the loop
        # already traced, so the two must agree on whose data this is.
        if (proposed_by, source) != (run.context.membership_id, run.context.agent):
            raise ValueError("a run proposes only as its own member and agent")  # a caller's bug

    def refuse(why: str, traced: str | None = None) -> ProposalError:
        detail = f"create {kind} by {proposed_by}: {traced or why}"
        trace.emit(Blocked, what="proposal", detail=detail, by=proposed_by, private=private)
        return ProposalError(why, traced)

    if known is None:
        raise refuse(f"no installed pack declares the proposal kind {kind!r}")
    if run is not None and run.tool.scope != known.scope:
        raise refuse(f"a tool for {run.tool.scope} data may not propose a {known.scope} change")
    if not _may_decide(known, _role(conn, proposed_by), proposed_by, proposed_by):
        raise refuse("only an owner may propose a change to household data")

    def checked(submitted: Mapping[str, Any]) -> dict[str, Any]:
        """Stripped before storing, so the text a person approves is the text that is applied."""
        try:
            valid = known.payload_model.model_validate(strip_controls_value(dict(submitted)))
            as_stored = valid.model_dump(mode="json")
            # Applying reads the stored form back. If that gives anything else, such as a validator
            # that converts dollars to cents a second time, the card would not match the write.
            if known.payload_model.model_validate(as_stored) != valid:
                raise ValueError("it changes when stored and read back")
        except ValueError as error:  # pydantic's ValidationError is a ValueError
            raise invalid(error) from None
        return as_stored

    def invalid(error: ValueError) -> ProposalError:
        # The error quotes the payload, which for a member's own data stays out of the trace.
        why = f"the payload is not a valid {kind}: {_problems(error)}"
        return refuse(why, traced="invalid payload" if private else None)

    stored = checked(payload) if known.prepare is None else {}
    clean_reason = strip_controls(reason)

    proposal_id = proposal_id or uuid4()
    with conn.transaction():
        jti = None
        if run is not None:
            jti, why = _check_run(conn, trace, run)
            if why is not None:
                raise refuse(why)
        if known.prepare is not None:
            as_member(conn, proposed_by, THE_MEMBER)
            context = PrepareContext(
                proposed_by, None if run is None else run.context.run_id, trace
            )
            try:
                prepared = known.prepare(conn, context, strip_controls_value(dict(payload)))
            except ValueError as error:
                raise invalid(error) from None
            stored = checked(prepared)
        made = conn.execute(
            "insert into proposal"
            " (id, run_id, capability_jti, tool, proposed_by, agent, kind, payload, reason,"
            " affected_rows, expires_at)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now() + %s::interval)"
            " on conflict (id) do nothing",
            (
                proposal_id,
                None if run is None else run.context.run_id,
                jti,
                None if run is None else run.tool.name,
                proposed_by,
                source,
                kind,
                Jsonb(stored),
                clean_reason,
                affected_rows,
                EXPIRES_AFTER,
            ),
        )
        if made.rowcount != 1:
            raise refuse("that id can't be used; look at what was saved")
        # Inside the transaction: if the trace can't be written, the proposal is not stored.
        trace.emit(
            ProposalEvent,
            proposal_id=proposal_id,
            kind=kind,
            # A member's own data must not reach the trace (rule 11). A hash still lets an audit
            # prove which text it was.
            payload={"sha256": content_hash(json.dumps(stored))} if private else stored,
            reason=content_hash(clean_reason) if private else clean_reason,
        )
    return proposal_id


def _problems(error: ValueError) -> str:
    """Pydantic's own text adds a link to its website, which the injection scan would flag when a
    model is told, as if the data had held it."""
    if not isinstance(error, ValidationError):
        return str(error)
    return "; ".join(
        f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
        for problem in error.errors(include_url=False)
    )


def _check_run(
    conn: Connection, trace: TraceWriter, run: AgentRun
) -> tuple[UUID | None, str | None]:
    """The token's id, and why the run may not propose, or None if it may."""
    result = check(conn, run.key, run.token, run.context, run.tool)
    trace.emit(
        CapabilityCheck,
        tool=run.tool.name,
        effect=run.tool.effect,
        jti=None if result.jti is None else str(result.jti),
        allowed=result.allowed,
        reason=f"to store the proposal: {result.reason}",
    )
    if result.allowed is not True:
        return result.jti, result.reason
    if run.tool.effect != "propose_write":
        return result.jti, f"the tool {run.tool.name} may not propose changes"
    return result.jti, None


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
            personal = kind is not None and kind.scope == "membership"
            with conn.transaction():
                if personal:
                    as_member(conn, member, THE_MEMBER)
                summary = _summary(conn, kind, row[2])
            visible.append(PendingProposal(*row[:10], summary=summary, personal=personal))
    return visible


def list_decided(
    conn: Connection, kinds: Kinds, member: UUID, since: datetime
) -> list[DecidedProposal]:
    """Decisions since a time that this member may see, newest first. The same rule as
    `list_pending`. An apply that failed is not here: it changed nothing, and undid its approval."""
    if _role(conn, member) is None:
        return []
    rows = conn.execute(
        "select p.id, p.kind, p.agent, a.decision, u.display_name, a.decided_at,"
        " (select count(*) from write_log w where w.proposal_id = p.id), p.proposed_by"
        " from approval a join proposal p on p.id = a.proposal_id"
        " join membership m on m.id = a.decided_by join app_user u on u.id = m.user_id"
        " where a.decided_at >= %s order by a.decided_at desc, a.id",
        (since,),
    ).fetchall()
    visible: list[DecidedProposal] = []
    for row in rows:
        kind = kinds.get(row[1])
        if row[7] == member or (kind is not None and kind.scope == "household"):
            visible.append(DecidedProposal(*row[:7]))
    return visible


def visible_proposal(conn: Connection, kinds: Kinds, proposal_id: UUID, member: UUID) -> bool:
    """May this member know this proposal exists? Whatever its status."""
    row = conn.execute(
        "select kind, proposed_by from proposal where id = %s", (proposal_id,)
    ).fetchone()
    if row is None or _role(conn, member) is None:
        return False
    kind = kinds.get(row[0])
    return row[1] == member or (kind is not None and kind.scope == "household")


def saved_changes(conn: Connection, kinds: Kinds, proposal_id: UUID, member: UUID) -> int | None:
    """How many changes this proposal made, or None if it made none that this member may know of.
    For after a lost connection: the reply is gone, and the record says what happened."""
    if not visible_proposal(conn, kinds, proposal_id, member):
        return None
    row = conn.execute(
        "select count(*) from write_log where proposal_id = %s", (proposal_id,)
    ).fetchone()
    return None if row is None or row[0] == 0 else int(row[0])


def proposed_at(conn: Connection, proposal_id: UUID) -> datetime | None:
    """When a proposal was stored. Says nothing about who may know it: ask `visible_proposal`."""
    row = conn.execute("select created_at from proposal where id = %s", (proposal_id,)).fetchone()
    return None if row is None else row[0]


def _summary(
    conn: Connection, kind: ProposalKind[Any] | None, payload: dict[str, Any]
) -> tuple[tuple[str, str], ...]:
    if kind is None or kind.describe is None:
        return ()
    try:
        checked = kind.payload_model.model_validate(payload)
    except ValueError:  # the pack changed since; approving will refuse it, so just show the payload
        return ()
    return tuple(kind.describe(conn, checked))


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


def take_place_of(
    conn: Connection, kinds: Kinds, old: UUID, new: UUID, decided_by: UUID, trace_root: Path
) -> Outcome:
    """Close `old` because `new`, just stored, is a changed version of it.

    Only one change can win. If someone decided or changed `old` first, `new` is the one that is
    closed, so that two versions never both wait to be applied.
    """
    note = f"replaced by {new}"
    outcome = reject(conn, kinds, old, decided_by, trace_root, note)
    if outcome.status == "done":
        return outcome
    undone = reject(conn, kinds, new, decided_by, trace_root, "someone else was first")
    why = "it was changed or decided while you were changing it; look at it again"
    if undone.status != "done":
        why = f"it was not closed ({outcome.message}), and the changed version {new} is waiting too"
    return Outcome("refused", why)


def _decide(
    conn: Connection,
    kinds: Kinds,
    proposal_id: UUID,
    decided_by: UUID,
    trace_root: Path,
    decision: Decision,
    note: str | None,
) -> Outcome:
    _require_idle(conn)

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
    private = True  # until the proposal is found and known to be the household's

    def refuse(why: str, shown: str | None = None) -> Outcome:
        detail = f"{decision} {proposal_id} by {decided_by}: {why}"
        trace.emit(Blocked, what="proposal", detail=detail, by=decided_by, private=private)
        return Outcome("refused", shown or why)

    # FOR UPDATE makes a second decision on this proposal wait here until the first has finished,
    # so it sees the final status. The lock is its own statement because a proposal can expire
    # during that wait: Postgres works out a locking query's columns before it waits. And
    # clock_timestamp(), not now(), which is when the transaction started.
    conn.execute("select 1 from proposal where id = %s for update", (proposal_id,))
    found = conn.execute(
        "select id, kind, payload, proposed_by, status, expires_at <= clock_timestamp(),"
        " affected_rows from proposal where id = %s",
        (proposal_id,),
    ).fetchone()
    if found is None:
        return refuse("no such proposal")
    row = _Row(*found)
    kind = kinds.get(row.kind)
    if kind is None:
        why = f"no installed pack declares the proposal kind {row.kind!r}"
        # It may be someone's own data, so only its proposer learns that it exists.
        return refuse(why, shown=None if decided_by == row.proposed_by else "no such proposal")
    private = kind.scope != "household"
    # The role as it is now, not as it was when the proposal was made or the session began.
    if not _may_decide(kind, _role(conn, decided_by), decided_by, row.proposed_by):
        if kind.scope == "membership":  # don't confirm that another member's proposal exists
            return refuse("not this member's own proposal", shown="no such proposal")
        return refuse("only an owner may decide a change to household data")

    finished_as = "applied" if decision == "approved" else "rejected"
    if row.status == finished_as:
        # A second click, not a refusal: what this person asked for has already happened.
        trace.emit(Notice, text=f"{proposal_id} is already {row.status}; asked by {decided_by}")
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
    context = ApplyContext(proposal_id, row.proposed_by, decided_by, trace)
    if kind.scope == "membership":  # who that is comes from the proposal's row, checked above
        as_member(conn, row.proposed_by, THE_MEMBER)
    if decision == "approved":
        try:
            changed = _apply(conn, kind, context, row, approval[0])
        except Exception as exc:
            raise _ApplyFailed(kind.scope) from exc
    elif kind.rejected is not None:
        kind.rejected(conn, context, kind.payload_model.model_validate(row.payload))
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
    row: _Row,
    approval_id: UUID,
) -> int:
    """Run the pack's apply function and log every row it says it wrote."""
    # The pack may have changed since this was stored, for example by adding a field with a
    # default. The person was not shown that, so it must not be applied.
    changed = ApplyError("the pack has changed since this was proposed; make a new proposal")
    try:
        payload = kind.payload_model.model_validate(row.payload)
    except ValueError:  # pydantic's ValidationError is a ValueError
        raise changed from None
    if payload.model_dump(mode="json") != row.payload:
        raise changed
    changes = kind.apply(conn, context, payload)
    if not changes:  # an apply that reports nothing would leave a write out of the log
        raise ApplyError("the change would not alter anything")
    if row.affected_rows is not None and len(changes) != row.affected_rows:
        raise ApplyError(
            f"it would change {len(changes)} rows, not the {row.affected_rows} shown;"
            " make a new proposal"
        )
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
    """The transaction did not finish. Record why.

    Only an apply that can't work closes the proposal. Any other error, such as a deadlock or a
    lost connection, says nothing about the proposal, and may have come before the permission
    check, so it stays pending and the trace holds no `approval` event.
    """
    cause = exc.__cause__ if isinstance(exc, _ApplyFailed) and exc.__cause__ else exc
    # A database error can quote the data it choked on. For a member's own data that must not
    # reach the trace (rule 11), so only the error's type is kept.
    household = isinstance(exc, _ApplyFailed) and exc.scope == "household"
    detail = repr(cause) if household else type(cause).__name__
    where = f"{decision} proposal"
    if conn.closed:
        # It may have died during the commit, so the write may have gone through. Don't guess.
        # The driver's own words are left out: they add nothing to this.
        detail = "outcome unknown: the database connection was lost"
        trace.emit(ErrorEvent, where=where, message=detail, recoverable=False)
        return Outcome(
            "failed",
            "the database connection was lost; check whether the proposal is still listed",
            unsure=True,
        )
    # OperationalError covers deadlocks, lock timeouts and cancelled queries: trouble with the
    # server at that moment, not with the change.
    final = isinstance(exc, _ApplyFailed) and not isinstance(
        cause, (psycopg.OperationalError, NotNow)
    )
    if isinstance(exc, _ApplyFailed) and isinstance(cause, ApplyError):
        # The pack or the harness said no. That is a refusal, not a fault.
        why = str(cause) if household else "the change can't be applied"
        text = f"{decision} {proposal_id} by {decided_by}: {why}"
        trace.emit(Blocked, what="proposal", detail=text, by=decided_by, private=not household)
    else:
        trace.emit(ErrorEvent, where=where, message=detail, recoverable=not final)
    why = str(cause) if isinstance(cause, ApplyError) else f"internal error: {type(cause).__name__}"
    if not final:
        return Outcome("failed", f"{why}.{STILL_PENDING}")
    trace.emit(
        ApprovalEvent,
        proposal_id=proposal_id,
        decision=decision,
        decided_by=decided_by,
        applied=False,
    )
    with conn.transaction():
        # Only from pending: another decision may have finished in between.
        conn.execute(
            "update proposal set status = 'failed' where id = %s and status = 'pending'",
            (proposal_id,),
        )
    return Outcome("failed", f"{why}. Nothing was changed.")
