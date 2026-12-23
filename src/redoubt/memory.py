"""A member's memory: short notes the agents may read, each one approved by that member.

The text has one home, `memory_entry.content`. A proposal, the write log and the trace hold the
entry's id, and erasing the text in that one place erases it. See docs/technical-design.md section
8 and docs/adr/0021-memory-is-written-by-its-member.md.

Row-level security keeps one member's rows from another's, so every transaction here says who is
acting (`as_member`). Nothing takes a member's id from a model, a payload or an address.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import TupleRow
from pydantic import BaseModel, ConfigDict, Field, field_validator

from redoubt.agents import AgentSpec, MemoryType, PackSpec
from redoubt.approvals import (
    STILL_PENDING,
    ApplyContext,
    ApplyError,
    Change,
    Kinds,
    NotNow,
    Outcome,
    PrepareContext,
    ProposalKind,
    approve,
    create_proposal,
    reject,
)
from redoubt.db.bootstrap import MAINT_ROLE
from redoubt.db.settings import DbSettings
from redoubt.injection import content_hash, strip_controls
from redoubt.loop import MemoryNote
from redoubt.members import THE_MEMBER, as_member
from redoubt.tools import Proposal, Tool, ToolContext, ToolError
from redoubt.trace import ErrorEvent, MemoryWrite, TraceError, TraceWriter, trace_path

Connection = psycopg.Connection[TupleRow]

KIND = "memory_write"
MAX_TEXT = 300
MAX_NOTES = 20  # what one run reads
MAX_LIVE = 100  # what one member may keep
PENDING_FOR = timedelta(hours=24)  # as long as its proposal: then the text is erased


class MemoryUnavailable(Exception):
    """A memory request can't be done. The message is safe to show."""


@dataclass(frozen=True)
class Entry:
    """One of the member's own entries, for the member's own eyes."""

    id: UUID
    type: str
    text: str
    agent: str | None  # None: shared with all of this member's agents
    status: str
    created_at: datetime
    expires_at: datetime | None


class Wanted(BaseModel):
    """What someone wants remembered. It becomes an entry, and the proposal gets the entry's id."""

    model_config = ConfigDict(extra="forbid")
    type: str
    text: str = Field(max_length=MAX_TEXT)
    agent: str | None = None  # None: all of them

    @field_validator("text")
    @classmethod
    def one_plain_line(cls, value: str) -> str:
        line = " ".join(strip_controls(value).split())
        if not line:
            raise ValueError("there is nothing to remember")
        return line


class MemoryPayload(BaseModel):
    """What is stored in the proposal. Never the text."""

    model_config = ConfigDict(extra="forbid")
    memory_entry: UUID


def _find_type(types: Sequence[MemoryType], name: str) -> MemoryType:
    for kind in types:
        if kind.name == name:
            return kind
    raise ValueError(f"the type must be one of: {', '.join(t.name for t in types)}")


def _log(conn: Connection, entry: UUID, member: UUID, actor: UUID, action: str, text: str) -> None:
    conn.execute(
        "insert into memory_change (memory_id, membership_id, actor_id, action, content_sha256)"
        " values (%s, %s, %s, %s, %s)",
        (entry, member, actor, action, content_hash(text)),
    )


def memory_kind(types: Sequence[MemoryType]) -> ProposalKind[MemoryPayload]:
    """The one way a memory is written. A pack with memory types declares it with its kinds."""

    def prepare(
        conn: Connection, context: PrepareContext, payload: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Runs in the transaction that stores the proposal, as the member who proposes it."""
        wanted = Wanted.model_validate(dict(payload))
        kind = _find_type(types, wanted.type)
        if wanted.agent is None and not kind.shareable:
            raise ValueError(f"a {kind.name} belongs to one agent; it can't be shared")
        context.trace.private.add(wanted.text)
        entry = uuid4()
        conn.execute(
            "insert into memory_entry"
            " (id, membership_id, agent, type, content, source_run, expires_at)"
            " values (%s, %s, %s, %s, %s, %s, now() + %s)",
            (
                entry,
                context.proposed_by,
                wanted.agent,
                kind.name,
                wanted.text,
                context.run_id,
                PENDING_FOR,
            ),
        )
        _log(conn, entry, context.proposed_by, context.proposed_by, "proposed", wanted.text)
        return {"memory_entry": str(entry)}

    def pending(conn: Connection, entry: UUID) -> tuple[str, str] | None:
        row = conn.execute(
            "select type, content from memory_entry where id = %s and status = 'pending'"
            " and expires_at > now() for update",
            (entry,),
        ).fetchone()
        return None if row is None else (row[0], row[1])

    def apply(conn: Connection, context: ApplyContext, payload: MemoryPayload) -> Sequence[Change]:
        found = pending(conn, payload.memory_entry)
        if found is None:
            raise ApplyError("this memory is gone; suggest it again")
        name, text = found
        live = conn.execute("select count(*) from memory_entry where status = 'live'").fetchone()
        if live is not None and live[0] >= MAX_LIVE:
            raise NotNow(f"there are already {MAX_LIVE} memories; delete one first")
        days = _find_type(types, name).retention_days
        conn.execute(
            "update memory_entry set status = 'live', expires_at = now() + %s where id = %s",
            (None if days is None else timedelta(days=days), payload.memory_entry),
        )
        member = context.proposed_by
        _log(conn, payload.memory_entry, member, context.decided_by, "approved", text)
        context.trace.emit(
            MemoryWrite,
            action="approved",
            entry_id=payload.memory_entry,
            proposal_id=context.proposal_id,
            memory_type=name,
            content_sha256=content_hash(text),
        )
        # No hash here: other members' commands can read this table, and a short text can be
        # guessed from its hash. memory_change has it, behind row-level security.
        after = {"status": "live"}
        return [Change("memory_entry", str(payload.memory_entry), {"status": "pending"}, after)]

    def rejected(conn: Connection, context: ApplyContext, payload: MemoryPayload) -> None:
        found = pending(conn, payload.memory_entry)
        if found is None:
            return  # erased already, by its member or by its age
        name, text = found
        conn.execute(
            "update memory_entry set status = 'rejected', content = null where id = %s",
            (payload.memory_entry,),
        )
        _log(conn, payload.memory_entry, context.proposed_by, context.decided_by, "rejected", text)
        context.trace.emit(
            MemoryWrite,
            action="rejected",
            entry_id=payload.memory_entry,
            proposal_id=context.proposal_id,
            memory_type=name,
            content_sha256=content_hash(text),
        )

    def describe(conn: Connection, payload: MemoryPayload) -> Sequence[tuple[str, str]]:
        row = conn.execute(
            "select type, content, agent from memory_entry where id = %s and content is not null",
            (payload.memory_entry,),
        ).fetchone()
        if row is None:
            return [("Remember", "(the text is gone; suggest it again)")]
        # A type can be removed from the pack while a note waits. Approving that note then fails.
        kind = next((t for t in types if t.name == row[0]), None)
        if kind is None:
            kept = "it can't be kept; this type of note is no longer used"
        else:
            days = kind.retention_days
            kept = "until you delete it" if days is None else f"{days} days"
        return [
            ("Remember", row[1]),
            ("Type", row[0]),
            ("Used by", "all of your agents" if row[2] is None else f"only {row[2]}"),
            ("Kept", kept),
        ]

    return ProposalKind(
        KIND, MemoryPayload, "membership", apply, describe, prepare=prepare, rejected=rejected
    )


# --- what a run reads ---


def notes_for(
    conn: Connection, membership_id: UUID, agent: AgentSpec, now: datetime | None = None
) -> list[MemoryNote]:
    """The live notes this agent may read for this member, newest first. `membership_id` is the
    run's own, from its caller."""
    if not agent.memory_reads:
        return []
    with conn.transaction():
        as_member(conn, membership_id, agent.name)
        rows = conn.execute(
            "select id, content from memory_entry where status = 'live' and type = any(%s)"
            " and (expires_at is null or expires_at > %s) order by created_at desc, id limit %s",
            (sorted(agent.memory_reads), now or datetime.now(UTC), MAX_NOTES),
        ).fetchall()
    return [MemoryNote(row[0], row[1]) for row in rows]


# --- what an agent may suggest ---


class SuggestArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str = Field(description="What kind of note it is")
    text: str = Field(description="The note, in one short sentence", max_length=MAX_TEXT)


def suggest_tool(types: Sequence[MemoryType], for_agent: str) -> Tool[Any]:
    """`suggest_memory`. A note is for all the member's agents, or, if its type can't be shared,
    for `for_agent`. The model has no say in that."""

    def handler(context: ToolContext, args: SuggestArgs) -> Proposal:
        try:
            kind = _find_type(types, args.type)
        except ValueError as error:
            raise ToolError(str(error)) from None
        agent = None if kind.shareable else for_agent
        payload = {"type": kind.name, "text": args.text, "agent": agent}
        return Proposal(KIND, payload, "The agent suggests remembering this.", 1)

    return Tool(
        name="suggest_memory",
        description=(
            "Suggest one note to remember about this member. They decide whether it is kept."
            f" The type is one of: {', '.join(t.name for t in types)}."
        ),
        args_model=SuggestArgs,
        effect="propose_write",
        scope="membership",
        roles=frozenset({"owner", "viewer"}),
        handler=handler,
        sensitive=True,
    )


# --- what the member does themselves ---


class MemberMemory:
    """One member's memory, for that member. Made from who is acting, and it can't be pointed at
    anyone else."""

    def __init__(self, conn: Connection, membership_id: UUID, trace_root: Path) -> None:
        self._conn = conn
        self._member = membership_id
        self._root = trace_root

    def list(self) -> list[Entry]:
        with self._conn.transaction():
            as_member(self._conn, self._member, THE_MEMBER)
            rows = self._conn.execute(
                "select id, type, content, agent, status, created_at, expires_at"
                " from memory_entry where status in ('live', 'pending')"
                " and (expires_at is null or expires_at > now()) order by created_at desc, id"
            ).fetchall()
        return [Entry(*row) for row in rows]

    def add(self, kinds: Kinds, type_name: str, text: str, agent: str | None) -> Outcome:
        """Save a note the member typed. Typing it is the approval, as when they correct a
        category, and it goes through the same checks and leaves the same records."""
        trace_id = uuid4()
        with TraceWriter(self._path(trace_id), trace_id) as trace:
            proposal = create_proposal(
                self._conn,
                kinds,
                trace,
                kind=KIND,
                payload={"type": type_name, "text": text, "agent": agent},
                reason="added by hand",
                proposed_by=self._member,
                source="memory",
                affected_rows=1,
            )
        try:
            outcome = approve(self._conn, kinds, proposal, self._member, self._root)
        except TraceError:
            self._take_back(proposal)  # the caller will say that nothing was done, so make it true
            raise
        if outcome.status == "failed" and not self._conn.closed:
            # They see the error now, and will type it again. It should not wait in Review too.
            if reject(self._conn, kinds, proposal, self._member, self._root).status != "done":
                self._take_back(proposal)
            said = outcome.message.removesuffix(STILL_PENDING)
            return replace(outcome, message=said)
        return outcome

    def _take_back(self, proposal: UUID) -> None:
        """Undo the first half of `add` when the second half did not happen and a rejection can't
        be traced. memory_change still records it."""
        with self._conn.transaction():
            as_member(self._conn, self._member, THE_MEMBER)
            row = self._conn.execute(
                "select m.id, m.content from memory_entry m join proposal p"
                " on p.payload ->> 'memory_entry' = m.id::text"
                " where p.id = %s and p.status = 'pending' and m.status = 'pending'"
                " for update of m",
                (proposal,),
            ).fetchone()
            if row is None:
                return
            self._conn.execute(
                "update memory_entry set status = 'deleted', content = null, deleted_at = now()"
                " where id = %s",
                (row[0],),
            )
            self._conn.execute(
                "update proposal set status = 'failed' where id = %s and status = 'pending'",
                (proposal,),
            )
            _log(self._conn, row[0], self._member, self._member, "deleted", row[1])

    def delete(self, entry: UUID) -> None:
        """Erase the text now. The row and the log stay, without it."""
        self._change(
            entry,
            "deleted",
            "update memory_entry set status = 'deleted', content = null, deleted_at = now()"
            " where id = %s and status in ('live', 'pending')",
        )

    def share(self, entry: UUID, types: Sequence[MemoryType]) -> None:
        """Let all of this member's agents use it."""
        found = next((e for e in self.list() if e.id == entry), None)
        if found is not None and not any(t.name == found.type and t.shareable for t in types):
            raise MemoryUnavailable(f"a {found.type} belongs to one agent; it can't be shared")
        self._change(
            entry,
            "shared",
            "update memory_entry set agent = null"
            " where id = %s and status = 'live' and agent is not null",
        )

    def unshare(self, entry: UUID, agent: str) -> None:
        """Keep it for one agent."""
        self._change(
            entry,
            "unshared",
            "update memory_entry set agent = %s where id = %s and status = 'live'"
            " and agent is null",
            agent,
        )

    def _change(self, entry: UUID, action: str, update: str, *first: str) -> None:
        trace_id = uuid4()
        with TraceWriter(self._path(trace_id), trace_id) as trace, self._conn.transaction():
            as_member(self._conn, self._member, THE_MEMBER)
            row = self._conn.execute(
                "select type, content from memory_entry where id = %s and content is not null"
                " for update",
                (entry,),
            ).fetchone()
            done = 0
            if row is not None:
                done = self._conn.execute(update.encode(), (*first, entry)).rowcount
            if row is None or done != 1:
                # The same words for another member's entry and for one that never was.
                raise MemoryUnavailable("there is no such memory, or that is done already")
            _log(self._conn, entry, self._member, self._member, action, row[1])
            trace.emit(
                MemoryWrite,
                action=action,
                entry_id=entry,
                memory_type=row[0],
                content_sha256=content_hash(row[1]),
            )

    def _path(self, trace_id: UUID) -> Path:
        return trace_path(self._root, trace_id, datetime.now(UTC).date())


@dataclass(frozen=True)
class MemorySetup:
    """A pack's types of note, and which agent reads a note that is for one agent only."""

    types: Sequence[MemoryType] = ()
    readers: Mapping[str, str] = field(default_factory=dict[str, str])

    def agent_for(self, type_name: str, *, private: bool) -> str | None:
        """None: all of the member's agents."""
        try:
            kind = _find_type(self.types, type_name)
        except ValueError as error:
            raise MemoryUnavailable(str(error)) from None
        return None if kind.shareable and not private else self.readers[type_name]


def memory_setup(pack: PackSpec) -> MemorySetup:
    readers = {
        kind.name: next(a.name for a in pack.agents if kind.name in a.memory_reads)
        for kind in pack.memory_types
    }
    return MemorySetup(tuple(pack.memory_types), readers)


# --- retention ---


def erase_expired(settings: DbSettings, trace_root: Path) -> int:
    """Erase the text of every entry past its date, pending ones included. Returns how many.

    Runs as redoubt_maint, which may do this and nothing else. A run never reads an expired note
    even when this has not run yet.
    """
    with settings.connect(MAINT_ROLE) as conn:
        found = conn.execute(
            "select id, membership_id, type, content from memory_entry"
            " where expires_at <= now() and content is not null for update skip locked"
        ).fetchall()
        if not found:
            return 0
        trace_id = uuid4()
        path = trace_path(trace_root, trace_id, datetime.now(UTC).date())
        with TraceWriter(path, trace_id) as trace:
            for entry, member, name, text in found:
                conn.execute(
                    "update memory_entry set status = 'deleted', content = null,"
                    " deleted_at = now() where id = %s",
                    (entry,),
                )
                conn.execute(
                    "insert into memory_change (memory_id, membership_id, action, content_sha256)"
                    " values (%s, %s, 'expired', %s)",
                    (entry, member, content_hash(text)),
                )
                trace.emit(
                    MemoryWrite,
                    action="expired",
                    entry_id=entry,
                    memory_type=name,
                    content_sha256=content_hash(text),
                )
            try:
                conn.commit()  # inside the trace, so that a commit that fails is in it too
            except psycopg.Error as error:
                trace.emit(
                    ErrorEvent,
                    where="memory retention",
                    message=f"not erased: {type(error).__name__}",
                    recoverable=True,
                )
                raise
    return len(found)
