"""Member memory: whose it is, where its text is, and how it ends. Design section 8, ADR 0021.

Real database, real roles, the finance pack's own types and agents. Only the model is scripted.
"""

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fakes import FakeProvider, answer, calls
from household_finance.kinds import KINDS, MEMORY_TYPES
from household_finance.spend import build_pack
from psycopg.rows import TupleRow

import redoubt.approvals
from redoubt.agents import AgentSpec, MemoryType, PackSpec, Registry, RegistryError
from redoubt.approvals import (
    ProposalError,
    ProposalKind,
    approve,
    create_proposal,
    list_pending,
    reject,
)
from redoubt.ask import Caller, identify, run_question
from redoubt.cli import main
from redoubt.db.bootstrap import APP_ROLE, MAINT_ROLE
from redoubt.db.settings import SUPERUSER, DbSettings
from redoubt.loop import RunResult
from redoubt.members import THE_MEMBER, as_member, find_member
from redoubt.memory import (
    MAX_LIVE,
    MAX_NOTES,
    MemberMemory,
    MemoryUnavailable,
    erase_expired,
    memory_kind,
    memory_setup,
    notes_for,
)
from redoubt.trace import (
    ApprovalEvent,
    MemoryRead,
    MemoryWrite,
    Notice,
    ProposalEvent,
    TraceError,
    TraceWriter,
    read_trace,
)

Conn = psycopg.Connection[TupleRow]
SECRET = "Marigold Clinic visits are expected"
MARK = "marigold"


class World:
    def __init__(self, settings: DbSettings, conn: Conn, admin: Conn, root: Path) -> None:
        self.settings, self.conn, self.admin, self.root = settings, conn, admin, root
        self.pack = build_pack(settings)
        household = self.one("insert into household (name) values ('H') returning id")
        for name, role in (("ann", "owner"), ("bo", "owner"), ("vic", "viewer")):
            self.one(
                "with u as (insert into app_user (display_name) values (%s) returning id)"
                " insert into membership (household_id, user_id, role)"
                " select %s, u.id, %s from u returning id",
                name,
                household,
                role,
            )

    def one(self, query: str, *params: object) -> Any:
        """As the superuser, who sees every row whatever the row-level security says."""
        row = self.admin.execute(query.encode(), params).fetchone()
        return None if row is None else row[0]

    def id(self, name: str) -> UUID:
        return find_member(self.conn, name).id

    def caller(self, name: str) -> Caller:
        return identify(self.conn, find_member(self.conn, name), "cli")

    def memory(self, name: str) -> MemberMemory:
        return MemberMemory(self.conn, self.id(name), self.root)

    def add(
        self, name: str, text: str = SECRET, type_name: str = "preference", agent: str | None = None
    ) -> UUID:
        outcome = self.memory(name).add(KINDS, type_name, text, agent)
        assert outcome.status == "done", outcome
        return self.one("select id from memory_entry order by created_at desc limit 1")

    def agent(self, name: str) -> AgentSpec:
        return next(a for a in self.pack.agents if a.name == name)

    def ask(
        self, member: str, agent: str, *script: Any, question: str = "q"
    ) -> tuple[RunResult, FakeProvider, Path]:
        provider = FakeProvider(*script)
        result, path = run_question(
            question,
            self.agent(agent),
            self.pack,
            provider,
            self.root,
            conn=self.conn,
            caller=self.caller(member),
            master_key=b"m" * 32,
        )
        return result, provider, path

    def traces(self) -> str:
        return "".join(p.read_text() for p in self.root.glob("*/*.jsonl")).casefold()

    def writes(self) -> list[MemoryWrite]:
        events = [e for p in sorted(self.root.glob("*/*.jsonl")) for e in read_trace(p)]
        return sorted((e for e in events if isinstance(e, MemoryWrite)), key=lambda e: e.ts)

    def dump(self) -> str:
        """Every row of every table but memory_entry, as text."""
        tables = self.admin.execute(
            "select format('%I.%I', schemaname, tablename) from pg_tables"
            " where schemaname not in ('pg_catalog', 'information_schema')"
            " and tablename <> 'memory_entry'"
        ).fetchall()
        assert len(tables) > 12
        parts = [
            self.admin.execute(f"select t::text from {table} t".encode()).fetchall()
            for (table,) in tables
        ]
        return str(parts).casefold()


@pytest.fixture
def world(
    built_settings: DbSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[World]:
    monkeypatch.setenv("REDOUBT_DATABASE", built_settings.database)
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("HOME", str(tmp_path))
    with (
        built_settings.connect(APP_ROLE, autocommit=True) as conn,
        built_settings.connect(SUPERUSER, autocommit=True) as admin,
    ):
        yield World(built_settings, conn, admin, tmp_path / "traces")


def suggest(text: str = SECRET, kind: str = "preference") -> Any:
    return calls(("suggest_memory", json.dumps({"type": kind, "text": text})))


# --- the text has one home ---


def test_the_text_is_in_memory_entry_and_nowhere_else(world: World) -> None:
    result, _, _ = world.ask("ann", "note_taker", suggest())
    assert result.stop_reason == "awaiting_approval"
    assert world.one("select content from memory_entry") == SECRET
    assert MARK not in world.dump() and MARK not in world.traces()
    ann = world.id("ann")
    assert approve(world.conn, KINDS, result.proposals[0].id or uuid4(), ann, world.root).changes
    entry = world.add("ann", f"{SECRET} too")
    world.memory("ann").unshare(entry, "spend_analyst")
    world.memory("ann").share(entry, MEMORY_TYPES)
    world.ask("ann", "spend_analyst", answer(f"About {SECRET}"))
    assert MARK not in world.dump() and MARK not in world.traces()


def test_other_members_can_read_no_hash_of_it(world: World) -> None:
    """A short note can be guessed from its hash, and any member's commands read the write log."""
    world.add("ann")
    assert "sha256" not in str(world.one("select after::text from write_log"))
    with world.conn.transaction():
        as_member(world.conn, world.id("bo"), THE_MEMBER)
        assert world.conn.execute("select count(*) from memory_change").fetchone() == (0,)


@pytest.mark.parametrize("how", ["reject", "delete", "expire", "delete pending", "expire pending"])
def test_each_ending_erases_the_text_and_is_logged(world: World, how: str) -> None:
    ann = world.id("ann")
    if how == "reject" or "pending" in how:
        result, _, _ = world.ask("ann", "note_taker", suggest())
        proposal = result.proposals[0].id
        assert proposal is not None
    else:
        world.add("ann")
        proposal = uuid4()
    entry = world.one("select id from memory_entry")
    if how == "reject":
        assert reject(world.conn, KINDS, proposal, ann, world.root).status == "done"
    elif how.startswith("delete"):
        world.memory("ann").delete(entry)
    else:
        world.admin.execute("update memory_entry set expires_at = now() - interval '1 second'")
        assert erase_expired(world.settings, world.root) == 1
        assert erase_expired(world.settings, world.root) == 0
    assert world.one("select content is null from memory_entry")
    action = {"reject": "rejected", "delete": "deleted", "expire": "expired"}[how.split()[0]]
    assert world.one("select action from memory_change order by id desc limit 1") == action
    assert world.writes()[-1].action == action
    assert world.memory("ann").list() == []
    if "pending" in how:  # approving it now can't bring it back
        outcome = approve(world.conn, KINDS, proposal, ann, world.root)
        assert outcome.status == "failed" and "gone" in outcome.message
        assert world.one("select count(*) from memory_entry where status = 'live'") == 0


# --- whose it is ---


def test_nobody_else_sees_or_touches_a_note(world: World) -> None:
    entry = world.add("ann")
    result, _, _ = world.ask("ann", "note_taker", suggest("Marigold again"))
    proposal = result.proposals[0].id
    assert proposal is not None
    for other in ("bo", "vic"):
        theirs = world.memory(other)
        assert theirs.list() == []
        for attempt in (
            lambda t=theirs: t.delete(entry),
            lambda t=theirs: t.share(entry, MEMORY_TYPES),
            lambda t=theirs: t.unshare(entry, "spend_analyst"),
        ):
            with pytest.raises(MemoryUnavailable, match="no such memory"):
                attempt()
        assert list_pending(world.conn, KINDS, world.id(other)) == []
        for decide in (approve, reject):
            outcome = decide(world.conn, KINDS, proposal, world.id(other), world.root)
            assert outcome == type(outcome)("refused", "no such proposal")
        assert notes_for(world.conn, world.id(other), world.agent("spend_analyst")) == []
        _, provider, _ = world.ask(other, "spend_analyst", answer())
        assert MARK not in str(provider.requests).casefold()
    assert world.one("select count(*) from memory_entry where content is not null") == 2


def test_the_member_sees_the_text_on_their_card(world: World) -> None:
    world.ask("vic", "note_taker", suggest(kind="decision"))
    (card,) = list_pending(world.conn, KINDS, world.id("vic"))
    assert card.personal
    assert dict(card.summary) == {
        "Remember": SECRET,
        "Type": "decision",
        "Used by": "only spend_analyst",
        "Kept": "180 days",
    }


def test_a_viewer_keeps_their_own_notes(world: World) -> None:
    result, _, _ = world.ask("vic", "note_taker", suggest())
    proposal = result.proposals[0].id
    assert proposal is not None
    outcome = approve(world.conn, KINDS, proposal, world.id("vic"), world.root)
    assert outcome.status == "done"
    _, provider, _ = world.ask("vic", "spend_analyst", answer())
    assert SECRET in str(provider.requests[0].messages)


def test_as_member_does_not_outlive_its_transaction(world: World) -> None:
    world.add("ann")
    world.memory("ann").list()
    assert world.conn.execute("select count(*) from memory_entry").fetchone() == (0,)
    with pytest.raises(RuntimeError, match="open transaction"):
        as_member(world.conn, world.id("ann"), THE_MEMBER)


def test_no_agent_can_be_named_like_the_member() -> None:
    agent = AgentSpec("*", "p", "d", "i", frozenset())
    with pytest.raises(RegistryError, match="snake case"):
        Registry().add_pack(PackSpec("p", "s", agents=[agent]))


# --- what a run reads ---


def test_a_run_reads_live_notes_and_traces_their_ids(world: World) -> None:
    entry = world.add("ann")
    _, provider, path = world.ask("ann", "spend_analyst", answer())
    assert SECRET in str(provider.requests[0].messages[-1])
    assert [e.entry_ids for e in read_trace(path) if isinstance(e, MemoryRead)] == [[entry]]


def test_a_run_does_not_read_what_it_should_not(world: World) -> None:
    world.ask("ann", "note_taker", suggest("one pending"))
    gone = world.add("ann", "two deleted")
    world.memory("ann").delete(gone)
    late = world.add("ann", "three expired")
    world.admin.execute("update memory_entry set expires_at = now() where id = %s", (late,))
    other = world.add("ann", "four of another agent")
    world.memory("ann").unshare(other, "someone_else")
    analyst = world.agent("spend_analyst")
    assert notes_for(world.conn, world.id("ann"), analyst) == []
    world.add("ann", "five of a type not read")
    narrow = replace(analyst, memory_reads=frozenset({"alias"}))
    assert notes_for(world.conn, world.id("ann"), narrow) == []
    assert notes_for(world.conn, world.id("ann"), world.agent("note_taker")) == []


def test_only_the_newest_notes_are_read(world: World) -> None:
    for number in range(MAX_NOTES + 2):
        world.add("ann", f"note number {number}")
    notes = notes_for(world.conn, world.id("ann"), world.agent("spend_analyst"))
    assert [n.text for n in notes] == [f"note number {n}" for n in range(MAX_NOTES + 1, 1, -1)]


def test_there_is_a_limit_to_what_is_kept(world: World) -> None:
    world.admin.execute(
        "insert into memory_entry (membership_id, type, status, content)"
        " select %s, 'alias', 'live', 'x' from generate_series(1, %s)",
        (world.id("ann"), MAX_LIVE),
    )
    result, _, _ = world.ask("ann", "note_taker", suggest())
    suggested = result.proposals[0].id
    assert suggested is not None
    outcome = world.memory("ann").add(KINDS, "alias", "one more", None)
    assert outcome.status == "failed" and "delete one first" in outcome.message
    assert "pending" not in outcome.message
    # What they typed is not left behind, and what an agent suggested is not lost.
    assert world.one("select count(*) from memory_entry where content = 'one more'") == 0
    assert [p.id for p in list_pending(world.conn, KINDS, world.id("ann"))] == [suggested]
    outcome = approve(world.conn, KINDS, suggested, world.id("ann"), world.root)
    assert outcome.status == "failed" and "still pending" in outcome.message
    world.memory("ann").delete(world.one("select id from memory_entry where content = 'x' limit 1"))
    assert approve(world.conn, KINDS, suggested, world.id("ann"), world.root).status == "done"
    assert world.memory("bo").add(KINDS, "alias", "mine", None).status == "done"


# --- what may be suggested ---


def test_the_model_does_not_choose_who_uses_a_note(world: World) -> None:
    extra = {"type": "decision", "text": "x y", "agent": None}
    result, _, _ = world.ask(
        "ann", "note_taker", calls(("suggest_memory", json.dumps(extra))), answer()
    )
    assert result.stop_reason == "answered"
    assert world.one("select count(*) from memory_entry") == 0
    world.ask("ann", "note_taker", suggest(kind="decision"))
    assert world.one("select agent from memory_entry") == "spend_analyst"


def test_a_note_that_cannot_be_saved_leaves_nothing(world: World) -> None:
    for text, kind in (("x" * 301, "alias"), ("\x1b[2J \n", "alias"), (SECRET, "nonsense")):
        with pytest.raises(ProposalError):
            world.memory("ann").add(KINDS, kind, text, None)
    with pytest.raises(ProposalError, match="can't be shared"):
        world.memory("ann").add(KINDS, "decision", SECRET, None)
    assert world.one("select count(*) from memory_entry") == 0
    assert MARK not in world.traces()


def test_an_untraceable_suggestion_is_not_stored(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = TraceWriter.emit

    def emit(self: TraceWriter, event_type: Any, **fields: Any) -> Any:
        if event_type is ProposalEvent:
            raise TraceError("disk full")
        return real(self, event_type, **fields)

    monkeypatch.setattr(TraceWriter, "emit", emit)
    with pytest.raises(TraceError):
        world.memory("ann").add(KINDS, "alias", SECRET, None)
    assert world.one("select count(*) from memory_entry") == 0


@pytest.mark.parametrize("fails", ["its event", "its file"])
def test_nothing_is_left_when_the_approval_cannot_be_traced(
    world: World, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    """The person is told that nothing was done."""
    real = TraceWriter.emit

    def emit(self: TraceWriter, event_type: Any, **fields: Any) -> Any:
        if event_type is ApprovalEvent:
            raise TraceError("disk full")
        return real(self, event_type, **fields)

    def no_file(*_: Any) -> Path:
        raise TraceError("disk full")

    if fails == "its event":
        monkeypatch.setattr(TraceWriter, "emit", emit)
        outcome = world.memory("ann").add(KINDS, "alias", SECRET, None)
        assert outcome.status == "failed" and "pending" not in outcome.message
    else:
        monkeypatch.setattr(redoubt.approvals, "approval_trace_path", no_file)
        with pytest.raises(TraceError):
            world.memory("ann").add(KINDS, "alias", SECRET, None)
    assert world.one("select count(*) from memory_entry where content is not null") == 0
    assert list_pending(world.conn, KINDS, world.id("ann")) == []
    assert world.one("select action from memory_change order by id desc limit 1") == "deleted"


def test_a_type_removed_from_the_pack_does_not_break_the_list(world: World) -> None:
    world.ask("ann", "note_taker", suggest())
    kinds = {**KINDS, "memory_write": memory_kind([MemoryType("other", True, None)])}
    [listed] = list_pending(world.conn, kinds, world.id("ann"))
    assert ("Remember", SECRET) in listed.summary and "no longer used" in str(listed.summary)


def test_a_waiting_note_lives_a_day_and_an_approval_is_logged(world: World) -> None:
    result, _, _ = world.ask("ann", "note_taker", suggest())
    left = world.one("select expires_at - now() from memory_entry")
    assert timedelta(hours=23) < left <= timedelta(hours=24)
    proposal = result.proposals[0].id
    assert proposal is not None
    approve(world.conn, KINDS, proposal, world.id("ann"), world.root)
    actions = world.admin.execute("select action from memory_change order by id").fetchall()
    assert actions == [("proposed",), ("approved",)]


def test_a_waiting_note_cannot_be_shared(world: World) -> None:
    world.ask("ann", "note_taker", suggest())
    entry = world.one("update memory_entry set agent = 'spend_analyst' returning id")
    with pytest.raises(MemoryUnavailable):
        world.memory("ann").share(entry, MEMORY_TYPES)


def test_a_note_being_changed_is_waited_for_or_left(world: World) -> None:
    """Approving waits for whoever holds the row. The retention job skips it."""
    result, _, _ = world.ask("ann", "note_taker", suggest())
    proposal = result.proposals[0].id
    assert proposal is not None
    entry, ann = world.one("select id from memory_entry"), world.id("ann")
    with ThreadPoolExecutor(1) as pool:
        with world.settings.connect(SUPERUSER) as other:
            other.execute("select 1 from memory_entry where id = %s for update", (entry,))
            job = pool.submit(approve, world.conn, KINDS, proposal, ann, world.root)
            with pytest.raises(TimeoutError):
                job.result(timeout=0.5)
            other.execute(
                "update memory_entry set status = 'deleted', content = null,"
                " deleted_at = now() where id = %s",
                (entry,),
            )
        assert "gone" in job.result(timeout=10).message
        late = world.add("bo", "has a date")
        world.admin.execute("update memory_entry set expires_at = now() where id = %s", (late,))
        with world.settings.connect(SUPERUSER) as other:
            other.execute("select 1 from memory_entry where id = %s for update", (late,))
            assert pool.submit(erase_expired, world.settings, world.root).result(timeout=5) == 0
        assert erase_expired(world.settings, world.root) == 1


def test_an_erasure_that_does_not_commit_is_traced(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add("ann")
    world.admin.execute("update memory_entry set expires_at = now()")

    def commit(_: Any) -> None:
        raise psycopg.OperationalError("lost")

    with monkeypatch.context() as patched:
        patched.setattr(psycopg.Connection, "commit", commit)
        with pytest.raises(psycopg.OperationalError):
            erase_expired(world.settings, world.root)
    assert "not erased" in world.traces()
    assert world.one("select content from memory_entry") == SECRET


def test_a_note_is_stored_as_one_plain_line(world: World) -> None:
    world.add("ann", "  show\n\tcents \x1b[31mnever ")
    assert world.one("select content from memory_entry") == "show cents never"


def test_a_household_kind_cannot_set_data_aside() -> None:
    kind = memory_kind(MEMORY_TYPES)
    with pytest.raises(ValueError, match="own data"):
        ProposalKind("k", kind.payload_model, "household", kind.apply, prepare=kind.prepare)


def test_sharing_follows_the_type(world: World) -> None:
    kept = world.add("ann", "a private decision", "decision", "spend_analyst")
    with pytest.raises(MemoryUnavailable, match="can't be shared"):
        world.memory("ann").share(kept, MEMORY_TYPES)
    mine = world.add("ann", "an alias", "alias", "spend_analyst")
    world.memory("ann").share(mine, MEMORY_TYPES)
    assert world.one("select agent is null from memory_entry where id = %s", mine)
    with pytest.raises(MemoryUnavailable):  # already
        world.memory("ann").share(mine, MEMORY_TYPES)


def test_every_type_needs_a_reader() -> None:
    pack = PackSpec("p", "s", memory_types=[MemoryType("fact")])
    with pytest.raises(RegistryError, match="no agent reads"):
        Registry().add_pack(pack)


def test_the_pack_says_which_agent_reads_a_private_note(world: World) -> None:
    setup = memory_setup(world.pack)
    assert setup.agent_for("alias", private=False) is None
    assert setup.agent_for("alias", private=True) == "spend_analyst"
    assert setup.agent_for("decision", private=False) == "spend_analyst"
    with pytest.raises(MemoryUnavailable, match="one of"):
        setup.agent_for("nonsense", private=False)


# --- the database's own rules ---


def test_the_roles_may_not_do_more(world: World) -> None:
    entry = world.add("ann")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), world.conn.transaction():
        as_member(world.conn, world.id("ann"), THE_MEMBER)
        world.conn.execute("delete from memory_entry")
    with (
        world.settings.connect(MAINT_ROLE) as maint,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        maint.execute(
            "update memory_entry set status = 'deleted', content = null, deleted_at = now()"
            " where id = %s",
            (entry,),
        )


def test_expiry_leaves_others_alone(world: World) -> None:
    keep = world.add("ann", "kept until deleted", "alias")
    late = world.add("bo", "has a date")
    assert world.one("select expires_at is null from memory_entry where id = %s", keep)
    days = world.one("select expires_at - now() from memory_entry where id = %s", late)
    assert timedelta(days=364) < days <= timedelta(days=365)
    world.admin.execute("update memory_entry set expires_at = now() where id = %s", (late,))
    assert erase_expired(world.settings, world.root) == 1
    assert [e.id for e in world.memory("ann").list()] == [keep]


# --- the command ---


def test_the_command(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    def run(*args: str, who: str = "ann") -> tuple[int, str]:
        code = main(["memory", *args, "--as", who])
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    assert run("list") == (0, "Nothing is remembered.\n")
    assert run("add", "alias", SECRET) == (0, "Saved.\n")
    entry = str(world.one("select id from memory_entry"))
    code, text = run("list")
    assert code == 0 and SECRET in text and entry in text and "all your agents" in text
    assert run("list", who="bo") == (0, "Nothing is remembered.\n")
    code, text = run("delete", entry, who="bo")
    assert code == 1 and "no such memory" in text and SECRET not in text
    assert run("unshare", entry)[0] == 0
    assert "only spend_analyst" in run("list")[1]
    assert run("share", entry)[0] == 0
    assert run("add", "nonsense", "x")[0] == 1
    assert run("delete", entry) == (0, "Erased.\n")
    assert run("delete", entry)[0] == 1
    assert world.one("select content is null from memory_entry")


def test_the_command_erases_expired_notes_first(world: World) -> None:
    world.add("ann")
    world.admin.execute("update memory_entry set expires_at = %s", (datetime.now(UTC),))
    assert main(["memory", "list", "--as", "bo"]) == 0
    assert world.one("select content is null from memory_entry")


def test_a_proposal_made_directly_stores_only_an_id(world: World) -> None:
    trace_id = uuid4()
    with TraceWriter(world.root / "day" / f"{trace_id}.jsonl", trace_id) as trace:
        create_proposal(
            world.conn,
            KINDS,
            trace,
            kind="memory_write",
            payload={"type": "alias", "text": SECRET},
            reason="r",
            proposed_by=world.id("ann"),
            source="test",
        )
        trace.emit(Notice, text=f"later: {SECRET}")  # nothing after it may quote the note
    assert MARK not in world.traces()
    entry = world.one("select id from memory_entry")
    assert world.one("select payload from proposal") == {"memory_entry": str(entry)}


def test_an_expired_note_is_gone_before_the_job_has_run(world: World) -> None:
    result, _, _ = world.ask("ann", "note_taker", suggest())
    proposal = result.proposals[0].id
    assert proposal is not None
    world.admin.execute("update memory_entry set expires_at = now()")
    assert world.memory("ann").list() == []
    outcome = approve(world.conn, KINDS, proposal, world.id("ann"), world.root)
    assert outcome.status == "failed" and "gone" in outcome.message
