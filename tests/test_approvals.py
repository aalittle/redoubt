"""Approvals: the only path to a write. Every test calls the production functions, as redoubt_app.

The kinds here are made up, because the harness must work without knowing any real one. `set_name`
renames an account (household data); `own_note` stands in for a member's own data.
"""

import contextlib
import io
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from conftest import ASK_ROLE
from psycopg import errors
from psycopg.rows import TupleRow
from pydantic import BaseModel, ConfigDict, Field, field_validator

from redoubt import review
from redoubt.agents import PackSpec, Registry, RegistryError
from redoubt.approvals import (
    ApplyContext,
    ApplyError,
    Change,
    Kinds,
    Outcome,
    ProposalError,
    ProposalKind,
    approve,
    create_proposal,
    list_pending,
    reject,
    together,
)
from redoubt.ask import show_trace
from redoubt.cli import main
from redoubt.db.bootstrap import APP_ROLE, OWNER_ROLE
from redoubt.db.command import command_connection
from redoubt.db.settings import SUPERUSER, DbSettings
from redoubt.people import ADD_MEMBER
from redoubt.trace import (
    ApprovalEvent,
    Blocked,
    ErrorEvent,
    Notice,
    TraceError,
    TraceWriter,
    read_trace,
)

Conn = psycopg.Connection[TupleRow]


class SetName(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: UUID
    name: str


class OwnNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


def apply_set_name(conn: Conn, context: ApplyContext, payload: SetName) -> Sequence[Change]:
    before = conn.execute(
        "select name from account where id = %s for update", (payload.account_id,)
    ).fetchone()
    if before is None:
        raise ApplyError("no such account")
    conn.execute("update account set name = %s where id = %s", (payload.name, payload.account_id))
    return [Change("account", str(payload.account_id), {"name": before[0]}, {"name": payload.name})]


def apply_own_note(conn: Conn, context: ApplyContext, payload: OwnNote) -> Sequence[Change]:
    conn.execute(
        "update app_user set display_name = %s where id ="
        " (select user_id from membership where id = %s)",
        (payload.text, context.proposed_by),
    )
    return [Change("app_user", str(context.proposed_by), None, {"hash": "x"})]


SET_NAME = ProposalKind("set_name", SetName, "household", apply_set_name)
OWN_NOTE = ProposalKind("own_note", OwnNote, "membership", apply_own_note)
KINDS = {"set_name": SET_NAME, "own_note": OWN_NOTE}


class World:
    """One household with two owners, a viewer and an account, plus helpers to propose."""

    def __init__(self, settings: DbSettings, conn: Conn, traces: Path) -> None:
        self.settings, self.conn, self.traces = settings, conn, traces
        household = self.one("insert into household (name) values ('H') returning id")
        self.owner, self.owner2, self.viewer = (
            self.one(
                "with u as (insert into app_user (display_name) values (%s) returning id)"
                " insert into membership (household_id, user_id, role)"
                " select %s, u.id, %s from u returning id",
                name,
                household,
                role,
            )
            for name, role in (("ann", "owner"), ("bo", "owner"), ("vic", "viewer"))
        )
        self.account = self.one(
            "insert into account (household_id, name, kind) values (%s, 'Old', 'other')"
            " returning id",
            household,
        )

    def one(self, query: str, *params: object) -> UUID:
        row = self.conn.execute(query.encode(), params).fetchone()
        assert row is not None
        return row[0]

    def value(self, query: str, *params: object) -> object:
        row = self.conn.execute(query.encode(), params).fetchone()
        return None if row is None else row[0]

    def propose(
        self,
        name: str = "New",
        reason: str = "tidier",
        by: UUID | None = None,
        rows: int | None = 1,
    ) -> UUID:
        with TraceWriter(self.traces / f"{uuid4()}.jsonl", uuid4()) as trace:
            return create_proposal(
                self.conn,
                KINDS,
                trace,
                kind="set_name",
                payload={"account_id": str(self.account), "name": name},
                reason=reason,
                proposed_by=by or self.owner,
                source="test",
                affected_rows=rows,
            )

    def propose_note(self, by: UUID) -> UUID:
        with TraceWriter(self.traces / f"{uuid4()}.jsonl", uuid4()) as trace:
            return create_proposal(
                self.conn,
                KINDS,
                trace,
                kind="own_note",
                payload={"text": "renamed"},
                reason="r",
                proposed_by=by,
                source="test",
            )

    def approve(self, proposal: UUID, by: UUID, kinds: object = None) -> Outcome:
        return approve(self.conn, kinds or KINDS, proposal, by, self.traces)  # type: ignore[arg-type]

    def status(self, proposal: UUID) -> object:
        return self.value("select status from proposal where id = %s", proposal)

    def account_name(self) -> object:
        return self.value("select name from account where id = %s", self.account)

    def assert_untouched(self) -> None:
        assert self.account_name() == "Old"
        assert self.value("select count(*) from write_log") == 0
        assert self.value("select count(*) from approval") == 0

    def events(self, proposal: UUID) -> list[object]:
        paths = sorted(self.traces.glob(f"*/approval-{proposal}-*.jsonl"))
        return [event for path in paths for event in read_trace(path)]


@pytest.fixture
def world(built_settings: DbSettings, tmp_path: Path) -> Iterator[World]:
    with built_settings.connect(APP_ROLE, autocommit=True) as conn:
        yield World(built_settings, conn, tmp_path)


def as_owner_role(world: World, statement: str, *params: object) -> None:
    """Set up a state the app itself may not create, such as a proposal already past its expiry."""
    with world.settings.connect(OWNER_ROLE, autocommit=True) as conn:
        conn.execute(statement.encode(), params)


# --- approving and rejecting ---


def test_approve_applies_and_records_everything(world: World) -> None:
    proposal = world.propose()
    assert world.account_name() == "Old"  # proposing alone writes nothing

    assert world.approve(proposal, world.owner) == Outcome("done", "applied", 1)

    assert world.account_name() == "New"
    assert world.status(proposal) == "applied"
    log = world.conn.execute(
        "select w.target_table, w.target_id, w.before, w.after, w.applied_by, a.decided_by,"
        " a.decision from write_log w join approval a on a.id = w.approval_id"
        " where w.proposal_id = %s",
        (proposal,),
    ).fetchall()
    assert log == [
        (
            "account",
            str(world.account),
            {"name": "Old"},
            {"name": "New"},
            world.owner,
            world.owner,
            "approved",
        )
    ]
    (event,) = world.events(proposal)
    assert isinstance(event, ApprovalEvent)
    assert (event.decision, event.applied, event.decided_by) == ("approved", True, world.owner)


def test_reject_closes_without_applying(world: World) -> None:
    proposal = world.propose()
    outcome = reject(world.conn, KINDS, proposal, world.owner, world.traces, "no\x1b[2Jthanks")
    assert outcome == Outcome("done", "rejected")
    assert world.account_name() == "Old"
    assert world.value("select count(*) from write_log") == 0
    assert world.value("select note from approval where decision = 'rejected'") == "nothanks"
    (event,) = world.events(proposal)
    assert isinstance(event, ApprovalEvent)
    assert (event.decision, event.applied) == ("rejected", False)

    assert world.approve(proposal, world.owner).status == "refused"
    assert world.account_name() == "Old"


# --- who may decide ---


def test_a_viewer_cannot_approve_or_reject(world: World) -> None:
    proposal = world.propose()
    for decide in (approve, reject):
        outcome = decide(world.conn, KINDS, proposal, world.viewer, world.traces)
        assert outcome == Outcome("refused", "only an owner may decide a change to household data")
    world.assert_untouched()
    assert world.status(proposal) == "pending"
    events = world.events(proposal)
    assert len(events) == 2 and all(isinstance(event, Blocked) for event in events)
    # A refused attempt must not get in the way of a real one.
    assert world.approve(proposal, world.owner).status == "done"


def test_the_role_is_read_when_deciding(world: World) -> None:
    proposal = world.propose()
    world.conn.execute("update membership set role = 'viewer' where id = %s", (world.owner,))
    assert world.approve(proposal, world.owner).status == "refused"
    world.assert_untouched()


def test_a_stranger_cannot_approve(world: World) -> None:
    proposal = world.propose()
    assert world.approve(proposal, uuid4()).status == "refused"
    world.assert_untouched()


def test_a_viewer_cannot_propose_household_changes(world: World) -> None:
    with pytest.raises(ProposalError, match="only an owner"):
        world.propose(by=world.viewer)
    assert world.value("select count(*) from proposal") == 0


def test_a_members_own_data_is_theirs_alone(world: World) -> None:
    proposal = world.propose_note(world.viewer)
    # Not visible to an owner, and not confirmed to exist.
    assert list_pending(world.conn, KINDS, world.owner) == []
    assert [p.id for p in list_pending(world.conn, KINDS, world.viewer)] == [proposal]
    assert world.approve(proposal, world.owner) == Outcome("refused", "no such proposal")
    assert world.approve(proposal, world.viewer).status == "done"
    # Written to the proposer, taken from the proposal row.
    names = "select u.display_name from app_user u join membership m on m.user_id = u.id"
    assert world.value(f"{names} where m.id = %s", world.viewer) == "renamed"
    assert world.value(f"{names} where m.id = %s", world.owner) == "ann"


def test_household_proposals_are_visible_to_every_member_but_not_strangers(world: World) -> None:
    proposal = world.propose()
    for member in (world.owner, world.owner2, world.viewer):
        assert [p.id for p in list_pending(world.conn, KINDS, member)] == [proposal]
    assert list_pending(world.conn, KINDS, uuid4()) == []


def test_an_undeclared_kind_is_shown_to_its_proposer_only_and_cannot_be_applied(
    world: World,
) -> None:
    proposal = world.propose()
    assert list_pending(world.conn, {}, world.owner2) == []
    assert [p.id for p in list_pending(world.conn, {}, world.owner)] == [proposal]
    outcome = approve(world.conn, {}, proposal, world.owner, world.traces)
    assert outcome.status == "refused"
    world.assert_untouched()


# --- the payload can't retarget or change ---


@pytest.mark.parametrize("extra", ["membership_id", "proposed_by", "note"])
def test_a_payload_field_the_kind_does_not_declare_is_refused(world: World, extra: str) -> None:
    with (
        TraceWriter(world.traces / "t.jsonl", uuid4()) as trace,
        pytest.raises(ProposalError, match="not a valid own_note"),
    ):
        create_proposal(
            world.conn,
            KINDS,
            trace,
            kind="own_note",
            payload={"text": "x", extra: "PRIVATE"},  # pydantic's error quotes this value
            reason="r",
            proposed_by=world.viewer,
            source="test",
        )
    assert world.value("select count(*) from proposal") == 0
    assert "PRIVATE" not in (world.traces / "t.jsonl").read_text()


def test_an_undeclared_kind_cannot_be_proposed(world: World) -> None:
    with (
        TraceWriter(world.traces / "t.jsonl", uuid4()) as trace,
        pytest.raises(ProposalError, match="no installed pack"),
    ):
        create_proposal(
            world.conn,
            KINDS,
            trace,
            kind="drop_everything",
            payload={},
            reason="r",
            proposed_by=world.owner,
            source="test",
        )
    assert world.value("select count(*) from proposal") == 0
    assert '"type":"blocked"' in (world.traces / "t.jsonl").read_text()


def both(world: World, *names: str) -> tuple[dict[str, ProposalKind[Any]], dict[str, Any]]:
    """A kind that renames the account twice, and a payload for it."""
    second = replace(SET_NAME, name="set_name_again")
    kinds = {"both": together("both", (SET_NAME, second))}
    account = str(world.account)
    parts = [
        {"kind": kind, "payload": {"account_id": account, "name": name}}
        for kind, name in zip(("set_name", "set_name_again"), names, strict=True)
    ]
    return kinds, {"parts": parts}


def store(world: World, kinds: Kinds, payload: dict[str, Any], rows: int | None) -> UUID:
    with TraceWriter(world.traces / f"{uuid4()}.jsonl", uuid4()) as trace:
        return create_proposal(
            world.conn,
            kinds,
            trace,
            kind="both",
            payload=payload,
            reason="r",
            proposed_by=world.owner,
            source="test",
            affected_rows=rows,
        )


def test_two_changes_in_one_proposal_are_applied_in_order_and_both_logged(world: World) -> None:
    kinds, payload = both(world, "First", "Second")
    proposal = store(world, kinds, payload, 2)
    (card,) = list_pending(world.conn, kinds, world.owner)
    assert card.summary[0] == ("Change 1 of 2", "set name")
    assert [value for name, value in card.summary if name == "name"] == ["First", "Second"]
    outcome = approve(world.conn, kinds, proposal, world.owner, world.traces)
    assert (outcome.status, outcome.changes) == ("done", 2)
    assert world.value("select name from account where id = %s", world.account) == "Second"
    logged = world.conn.execute(
        "select before ->> 'name', after ->> 'name' from write_log where proposal_id = %s"
        " order by id",
        (proposal,),
    ).fetchall()
    assert logged == [("Old", "First"), ("First", "Second")]


def test_if_one_of_two_changes_fails_neither_is_made(world: World) -> None:
    def refuses(conn: Conn, context: ApplyContext, payload: SetName) -> Sequence[Change]:
        raise ApplyError("not this one")

    _, payload = both(world, "First", "Second")
    second = replace(SET_NAME, name="set_name_again", apply=refuses)
    kinds = {"both": together("both", (SET_NAME, second))}
    proposal = store(world, kinds, payload, 2)
    outcome = approve(world.conn, kinds, proposal, world.owner, world.traces)
    assert outcome.status == "failed" and "not this one" in outcome.message
    assert world.value("select name from account where id = %s", world.account) == "Old"
    assert world.value("select count(*) from write_log") == 0


def test_each_part_is_held_to_its_own_kind(world: World) -> None:
    kinds, payload = both(world, "First", "Second")
    one, two = payload["parts"]
    for wrong in (
        [one],
        [two, one],
        [one, one],
        [one, {**two, "kind": "own_note"}],
        [one, {**two, "payload": {**two["payload"], "extra": 1}}],
        [one, {**two, "payload": {}}],
    ):
        with pytest.raises(ProposalError, match="not a valid both"):
            store(world, kinds, {"parts": wrong}, 2)


def test_a_members_own_change_can_not_be_put_together_with_others() -> None:
    for kinds in ((SET_NAME, OWN_NOTE), (SET_NAME,)):
        with pytest.raises(ValueError, match="two or more kinds of household change"):
            together("both", kinds)


def test_a_kind_must_forbid_unknown_fields_and_name_a_real_scope() -> None:
    class Loose(BaseModel):
        text: str

    with pytest.raises(ValueError, match="forbid"):
        ProposalKind("loose", Loose, "household", lambda *_: [])
    with pytest.raises(ValueError, match="scope"):
        ProposalKind("odd", OwnNote, "everyone", lambda *_: [])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "statement",
    [
        "update proposal set payload = '{}'",
        "update proposal set proposed_by = (select id from membership limit 1)",
        "update proposal set expires_at = now() + interval '1 year'",
        "update proposal set reason = 'x', status = 'pending'",
        "delete from proposal",
        "update approval set decided_by = (select id from membership limit 1)",
        "delete from approval",
    ],
)
def test_the_app_cannot_edit_a_proposal_or_a_decision(world: World, statement: str) -> None:
    proposal = world.propose()
    world.approve(proposal, world.owner)
    with pytest.raises(errors.InsufficientPrivilege):
        world.conn.execute(statement.encode())


def test_generated_sql_cannot_reach_proposals(world: World) -> None:
    with world.settings.connect(ASK_ROLE, autocommit=True) as conn:
        for table in ("proposal", "approval", "write_log"):
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(f"select * from public.{table}".encode())


# --- expiry, repeats and races ---


def test_an_expired_proposal_is_refused_and_not_listed(world: World) -> None:
    proposal = world.propose()
    as_owner_role(world, "update proposal set expires_at = now() - interval '1 second'")
    assert list_pending(world.conn, KINDS, world.owner) == []
    outcome = world.approve(proposal, world.owner)
    assert outcome.status == "refused" and "expired" in outcome.message
    assert world.status(proposal) == "expired"
    world.assert_untouched()


def test_approving_twice_applies_once(world: World) -> None:
    proposal = world.propose()
    world.approve(proposal, world.owner)
    world.conn.execute("update account set name = 'Later'")
    assert world.approve(proposal, world.owner2).status == "already"
    assert world.account_name() == "Later"  # applying again would have put "New" back
    assert world.value("select count(*) from write_log") == 1


def wait_until(check: Callable[[], object], seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def test_two_approvals_at_once_apply_once(world: World) -> None:
    proposal = world.propose()
    started, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def slow(conn: Conn, context: ApplyContext, payload: SetName) -> Sequence[Change]:
        calls.append(1)
        started.set()
        assert release.wait(20)
        return apply_set_name(conn, context, payload)

    kinds = {"set_name": ProposalKind("set_name", SetName, "household", slow)}
    outcomes: dict[str, Outcome] = {}

    def run(label: str) -> None:
        with world.settings.connect(APP_ROLE, autocommit=True) as conn:
            outcomes[label] = approve(conn, kinds, proposal, world.owner, world.traces)

    first = threading.Thread(target=run, args=("first",))
    second = threading.Thread(target=run, args=("second",))
    try:
        first.start()
        assert started.wait(10)
        second.start()
        # The second is waiting on a lock, or (with the lock removed) already inside `slow`.
        waiting = (
            "select count(*) from pg_stat_activity where datname = current_database()"
            " and wait_event_type = 'Lock'"
        )
        wait_until(lambda: world.value(waiting) or len(calls) > 1)
    finally:
        release.set()
        first.join(20)
        second.join(20)
    assert (outcomes["first"].status, outcomes["second"].status) == ("done", "already")
    assert calls == [1]
    assert world.value("select count(*) from write_log") == 1


# --- failure ---


def failing(error: Exception) -> dict[str, ProposalKind[SetName]]:
    """Writes first, then fails, so a test can see the write being undone."""

    def apply(conn: Conn, context: ApplyContext, payload: SetName) -> Sequence[Change]:
        apply_set_name(conn, context, payload)
        raise error

    return {"set_name": ProposalKind("set_name", SetName, "household", apply)}


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (ApplyError("that name is taken"), "that name is taken. Nothing was changed."),
        (RuntimeError("SECRET detail"), "internal error: RuntimeError. Nothing was changed."),
        (PermissionError("disk"), "internal error: PermissionError. Nothing was changed."),
    ],
)
def test_a_failed_apply_changes_nothing(world: World, error: Exception, shown: str) -> None:
    proposal = world.propose()
    outcome = world.approve(proposal, world.owner, failing(error))
    assert outcome == Outcome("failed", shown)
    world.assert_untouched()
    assert world.status(proposal) == "failed"
    failure, decision = world.events(proposal)
    if isinstance(error, ApplyError):  # someone said no: a refusal, not a fault
        assert isinstance(failure, Blocked) and str(error) in failure.detail
        assert (failure.what, failure.by, failure.private) == ("proposal", world.owner, False)
    else:
        assert isinstance(failure, ErrorEvent) and str(error) in failure.message
    assert isinstance(decision, ApprovalEvent) and not decision.applied
    # Failed is final: the same proposal can't be tried again.
    assert world.approve(proposal, world.owner).status == "refused"
    world.assert_untouched()


def test_an_apply_that_reports_no_change_is_undone(world: World) -> None:
    def quiet(conn: Conn, context: ApplyContext, payload: SetName) -> Sequence[Change]:
        apply_set_name(conn, context, payload)
        return []  # wrote a row and did not say so

    kinds = {"set_name": ProposalKind("set_name", SetName, "household", quiet)}
    assert world.approve(world.propose(rows=None), world.owner, kinds).status == "failed"
    world.assert_untouched()


def test_an_apply_that_hides_a_database_error_still_fails(world: World) -> None:
    def hides(conn: Conn, context: ApplyContext, payload: SetName) -> Sequence[Change]:
        with contextlib.suppress(psycopg.Error):
            conn.execute("select 1/0")
        return [Change("account", "x", None, {"name": "pretend"})]

    kinds = {"set_name": ProposalKind("set_name", SetName, "household", hides)}
    assert world.approve(world.propose(), world.owner, kinds).status == "failed"
    world.assert_untouched()


def test_a_private_failure_keeps_its_text_out_of_the_trace(world: World) -> None:
    def leaky(conn: Conn, context: ApplyContext, payload: OwnNote) -> Sequence[Change]:
        raise RuntimeError("PRIVATE TEXT")

    proposal = world.propose_note(world.viewer)
    kinds = {"own_note": ProposalKind("own_note", OwnNote, "membership", leaky)}
    assert world.approve(proposal, world.viewer, kinds).status == "failed"
    failure = world.events(proposal)[0]
    assert isinstance(failure, ErrorEvent) and failure.message == "RuntimeError"


def test_a_payload_the_pack_no_longer_accepts_is_a_refusal(world: World) -> None:
    class Renamed(BaseModel):
        model_config = ConfigDict(extra="forbid")
        title: str

    proposal = world.propose()
    kinds = {"set_name": ProposalKind("set_name", Renamed, "household", lambda *_: [])}
    assert "the pack has changed" in world.approve(proposal, world.owner, kinds).message
    assert isinstance(world.events(proposal)[0], Blocked)


def test_a_private_refusal_keeps_its_text_out_of_the_trace(world: World) -> None:
    def says_no(conn: Conn, context: ApplyContext, payload: OwnNote) -> Sequence[Change]:
        raise ApplyError("PRIVATE TEXT")

    proposal = world.propose_note(world.viewer)
    kinds = {"own_note": ProposalKind("own_note", OwnNote, "membership", says_no)}
    assert "PRIVATE TEXT" in world.approve(proposal, world.viewer, kinds).message
    failure = world.events(proposal)[0]
    assert isinstance(failure, Blocked) and "PRIVATE" not in failure.detail
    assert (failure.by, failure.private) == (world.viewer, True)


def test_no_trace_means_no_decision(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    proposal = world.propose()
    blocked = world.traces / "a-file"
    blocked.write_text("")
    with pytest.raises(TraceError):  # the trace file can't be created
        approve(world.conn, KINDS, proposal, world.owner, blocked)
    world.assert_untouched()

    def full_disk(*_: object, **__: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(TraceWriter, "emit", full_disk)
    with pytest.raises(OSError):  # it was created, but the decision can't be written to it
        world.approve(proposal, world.owner)
    monkeypatch.undo()
    world.assert_untouched()
    assert world.status(proposal) == "pending"


def test_a_failed_rejection_leaves_the_proposal_pending(world: World) -> None:
    proposal = world.propose()
    as_owner_role(world, "alter table approval add constraint t check (decision = 'approved')")
    outcome = reject(world.conn, KINDS, proposal, world.owner, world.traces)
    assert outcome.status == "failed" and "still pending" in outcome.message
    assert world.status(proposal) == "pending"


def test_a_failure_does_not_overwrite_a_decision_made_in_between(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal = world.propose()
    real_emit = TraceWriter.emit

    def approve_first(self: TraceWriter, event_type: type, **fields: object) -> object:
        # The failed apply has rolled back and let go of the row. Someone else approves now.
        if event_type is Blocked:
            with world.settings.connect(APP_ROLE, autocommit=True) as other:
                assert approve(other, KINDS, proposal, world.owner2, world.traces).status == "done"
        return real_emit(self, event_type, **fields)

    monkeypatch.setattr(TraceWriter, "emit", approve_first)
    assert world.approve(proposal, world.owner, failing(ApplyError("no"))).status == "failed"
    assert world.status(proposal) == "applied"


def test_a_decision_refuses_a_borrowed_transaction(world: World) -> None:
    proposal = world.propose()
    with world.conn.transaction(), pytest.raises(RuntimeError, match="no open transaction"):
        world.approve(proposal, world.owner)
    world.assert_untouched()


# --- found by the adversarial review of #75 ---


def test_a_private_proposal_leaves_only_hashes_in_the_trace(world: World) -> None:
    with TraceWriter(world.traces / "t.jsonl", uuid4()) as trace:
        create_proposal(
            world.conn,
            KINDS,
            trace,
            kind="own_note",
            payload={"text": "PRIVATE TEXT"},
            reason="PRIVATE REASON",
            proposed_by=world.viewer,
            source="test",
        )
    written = (world.traces / "t.jsonl").read_text()
    assert "PRIVATE" not in written
    assert written.count("sha256:") == 2


def test_stored_text_has_no_control_characters(world: World) -> None:
    # Checked in the database: the card strips again, so it would hide a missing strip here.
    proposal = world.propose(name="a\x1b[2Jb", reason="c\u202ed")
    row = world.conn.execute(
        "select payload ->> 'name', reason from proposal where id = %s", (proposal,)
    ).fetchone()
    assert row == ("ab", "cd")


def test_a_proposal_that_expires_while_waiting_for_the_lock_is_refused(world: World) -> None:
    proposal = world.propose()
    as_owner_role(world, "update proposal set expires_at = clock_timestamp() + interval '1 second'")
    outcomes: list[Outcome] = []

    def run() -> None:
        with world.settings.connect(APP_ROLE, autocommit=True) as conn:
            outcomes.append(approve(conn, KINDS, proposal, world.owner, world.traces))

    waiter = threading.Thread(target=run)
    with world.settings.connect(APP_ROLE) as holder:
        holder.execute("select 1 from proposal for update")
        waiter.start()
        wait_until(
            lambda: world.value(
                "select count(*) from pg_stat_activity where datname = current_database()"
                " and wait_event_type = 'Lock'"
            )
        )
        assert world.value(
            "select expires_at > clock_timestamp() from proposal"
        )  # it began in time
        wait_until(lambda: world.value("select expires_at < clock_timestamp() from proposal"))
        holder.rollback()  # a rollback: after a commit Postgres would recheck the row by itself
    waiter.join(20)
    assert [outcome.status for outcome in outcomes] == ["refused"]
    world.assert_untouched()


class Dollars(BaseModel):
    """Converts on the way in, so reading the stored form back converts again."""

    model_config = ConfigDict(extra="forbid")
    cents: int

    @field_validator("cents", mode="before")
    @classmethod
    def to_cents(cls, value: int) -> int:
        return value * 100


def test_a_payload_that_changes_when_read_back_is_refused(world: World) -> None:
    kinds = {"pay": ProposalKind("pay", Dollars, "household", lambda *_: [])}
    with (
        TraceWriter(world.traces / "t.jsonl", uuid4()) as trace,
        pytest.raises(ProposalError, match="read back"),
    ):
        create_proposal(
            world.conn,
            kinds,
            trace,
            kind="pay",
            payload={"cents": 5},
            reason="r",
            proposed_by=world.owner,
            source="test",
        )


def test_a_field_added_after_the_card_was_shown_is_not_applied(world: World) -> None:
    class Wider(SetName):
        all_accounts: bool = True

    proposal = world.propose()
    kinds = {"set_name": ProposalKind("set_name", Wider, "household", apply_set_name)}
    outcome = world.approve(proposal, world.owner, kinds)
    assert outcome.status == "failed" and "the pack has changed" in outcome.message
    world.assert_untouched()


def test_a_kind_may_not_hide_a_payload_field() -> None:
    class Hidden(BaseModel):
        model_config = ConfigDict(extra="forbid")
        text: str = Field(exclude=True)

    with pytest.raises(ValueError, match="hidden"):
        ProposalKind("sly", Hidden, "household", lambda *_: [])


def test_an_apply_that_changes_more_rows_than_shown_is_undone(world: World) -> None:
    outcome = world.approve(world.propose(rows=3), world.owner)
    assert outcome.status == "failed" and "1 rows, not the 3 shown" in outcome.message
    world.assert_untouched()


def test_an_undeclared_kind_does_not_reveal_that_a_proposal_exists(world: World) -> None:
    proposal = world.propose_note(world.viewer)
    outcome = approve(world.conn, {}, proposal, world.owner, world.traces)
    assert outcome == Outcome("refused", "no such proposal")


def test_a_lost_connection_is_traced_as_unknown(world: World) -> None:
    def drops(conn: Conn, context: ApplyContext, payload: SetName) -> Sequence[Change]:
        conn.close()
        raise psycopg.OperationalError("gone")

    proposal = world.propose()
    kinds = {"set_name": ProposalKind("set_name", SetName, "household", drops)}
    with world.settings.connect(APP_ROLE, autocommit=True) as conn:
        outcome = approve(conn, kinds, proposal, world.owner, world.traces)
    assert outcome.status == "failed" and "connection was lost" in outcome.message
    (event,) = world.events(proposal)  # and no approval event claiming applied=false
    assert isinstance(event, ErrorEvent) and "outcome unknown" in event.message


def test_a_passing_server_problem_leaves_the_proposal_pending(world: World) -> None:
    proposal = world.propose()
    outcome = world.approve(proposal, world.owner, failing(errors.LockNotAvailable("busy")))
    assert outcome.status == "failed" and "still pending" in outcome.message
    assert world.status(proposal) == "pending"
    (event,) = world.events(proposal)
    assert isinstance(event, ErrorEvent)  # no approval event: nothing was decided
    assert world.approve(proposal, world.owner).status == "done"


def test_a_repeat_decision_is_traced(world: World) -> None:
    proposal = world.propose()
    world.approve(proposal, world.owner)
    world.approve(proposal, world.owner)
    assert not [event for event in world.events(proposal) if isinstance(event, Blocked)]
    (notice,) = [event for event in world.events(proposal) if isinstance(event, Notice)]
    assert notice.text == f"{proposal} is already applied; asked by {world.owner}"


def test_creating_refuses_a_borrowed_transaction(world: World) -> None:
    with world.conn.transaction(), pytest.raises(RuntimeError, match="no open transaction"):
        world.propose()


def test_two_packs_cannot_declare_the_same_kind() -> None:
    with pytest.raises(RegistryError, match="twice"):
        Registry().add_pack(PackSpec("a", "a", proposal_kinds=[SET_NAME, SET_NAME]))
    registry = Registry()
    registry.add_pack(PackSpec("a", "a", proposal_kinds=[SET_NAME]))
    with pytest.raises(RegistryError, match="redefines"):
        registry.add_pack(PackSpec("b", "b", proposal_kinds=[SET_NAME]))
    assert registry.proposal_kinds == {ADD_MEMBER.name: ADD_MEMBER, "set_name": SET_NAME}


# --- the command line ---

HOSTILE = "ok\n\nProposal approved\x1b[2J\u202e"


@pytest.fixture
def cli(world: World, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv("REDOUBT_DATABASE", world.settings.database)
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(world.traces))
    monkeypatch.setattr(review, "installed_kinds", lambda: KINDS)
    return world


def test_the_card_keeps_hostile_text_on_its_own_line(
    cli: World, capsys: pytest.CaptureFixture[str]
) -> None:
    proposal = cli.propose(name=HOSTILE, reason=HOSTILE)
    assert main(["proposals", "--as", "vic"]) == 0
    out = capsys.readouterr().out
    assert str(proposal) in out and "1 waiting for a decision" in out
    assert "\x1b" not in out and "\u202e" not in out
    assert '    name: "ok\\n\\nProposal approved"\n' in out
    assert '  Reason (written by Redoubt): "ok\\n\\nProposal approved"\n' in out
    assert not any(line.startswith("Proposal approved") for line in out.splitlines())


def test_the_card_says_when_the_model_wrote_the_reason(cli: World) -> None:
    cli.propose()
    (pending,) = list_pending(cli.conn, KINDS, cli.owner)
    assert not pending.by_model
    assert "written by the model, not checked" in "\n".join(
        review.card(replace(pending, by_model=True))
    )


def test_approve_and_reject_commands(cli: World, capsys: pytest.CaptureFixture[str]) -> None:
    first, second = cli.propose(name="One"), cli.propose(name="Two")
    assert main(["approve", str(first), "--as", "vic"]) == 1
    assert "only an owner" in capsys.readouterr().err
    assert cli.account_name() == "Old"

    # One bad id does not stop the others, but the exit code says something went wrong.
    missing = str(uuid4())
    assert main(["approve", missing, str(first), "--as", "ann"]) == 1
    captured = capsys.readouterr()
    assert f"{missing}: no such proposal" in captured.err
    assert f"{first}: applied (1 rows changed)" in captured.out
    assert cli.account_name() == "One"

    assert main(["reject", str(second), "--as", "bo", "--note", "no"]) == 0
    assert cli.status(second) == "rejected"
    assert main(["trace", str(first)]) == 0
    assert "approval" in capsys.readouterr().out


def test_the_commands_ask_who_you_are(cli: World, capsys: pytest.CaptureFixture[str]) -> None:
    proposal = cli.propose()
    assert main(["approve", str(proposal)]) == 1
    assert "--as: ann, bo, vic" in capsys.readouterr().err
    assert main(["approve", str(proposal), "--as", "nobody"]) == 1
    cli.assert_untouched()


def test_trace_of_a_run_includes_later_decisions(world: World, tmp_path: Path) -> None:
    run_id = uuid4()
    day = tmp_path / "2026-01-01"
    with TraceWriter(day / f"{run_id}.jsonl", run_id) as trace:
        proposal = create_proposal(
            world.conn,
            KINDS,
            trace,
            kind="set_name",
            payload={"account_id": str(world.account), "name": "New"},
            reason="r",
            proposed_by=world.owner,
            source="test",
        )
    world.approve(proposal, world.owner)
    out = io.StringIO()
    assert show_trace(tmp_path, str(run_id), out, io.StringIO()) == 0
    assert "Decision on a proposal, made later:" in out.getvalue()
    assert "applied=True" in out.getvalue()


def test_padding_cannot_fake_a_card_line(cli: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    fake = "Reason (written by Redoubt): routine"
    # Enough different padding that some copy lands at a line start wherever the wrap falls.
    cli.propose(name="".join(" " * n + fake for n in range(40, 90)), reason="\u754c" * 100)
    (pending,) = list_pending(cli.conn, KINDS, cli.owner)
    lines = review.card(pending)
    assert max(len(line) for line in lines) < 80  # so the terminal never wraps by itself
    assert len([line for line in lines if line.lstrip().startswith("Reason")]) == 1
    wide = [line for line in lines if "\u754c" in line]
    assert max(len(line) + line.count("\u754c") for line in wide) < 80


def test_the_card_tells_values_apart(cli: World) -> None:
    cli.propose()
    (pending,) = list_pending(cli.conn, KINDS, cli.owner)

    def shown(value: object) -> str:
        return review.card(replace(pending, payload={"v": value}))[-2].strip()

    assert [shown(v) for v in (5, "5", None, "null", "", "x ", "\u3164")] == [
        "v: 5",
        'v: "5"',
        "v: null",
        'v: "null"',
        'v: ""',
        'v: "x "',
        'v: "\\u3164"',
    ]


def test_hostile_names_and_errors_stay_on_one_line(
    cli: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal = cli.propose()
    bad = "x\nerror: fake\x1b[2J" + " " * 90 + "Proposal approved"
    cli.conn.execute("update app_user set display_name = %s where display_name = 'ann'", (bad,))
    assert main(["proposals", "--as", "bo"]) == 0
    assert not any(
        ln.startswith(("error", "Prop")) for ln in capsys.readouterr().out.splitlines()[1:]
    )
    assert main(["proposals"]) == 1  # lists the member names in the error
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "\x1b" not in err and "  " not in err

    monkeypatch.setattr(review, "installed_kinds", lambda: failing(ApplyError(bad)))
    assert main(["approve", str(proposal), "--as", "bo"]) == 1
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "\x1b" not in err and "  " not in err


def test_a_lost_connection_stops_the_rest(
    cli: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def drops(conn: Conn, context: ApplyContext, payload: SetName) -> Sequence[Change]:
        conn.close()
        raise psycopg.OperationalError("gone")

    first, second = cli.propose(), cli.propose()
    kinds = {"set_name": ProposalKind("set_name", SetName, "household", drops)}
    monkeypatch.setattr(review, "installed_kinds", lambda: kinds)
    assert main(["approve", str(first), str(second), "--as", "ann"]) == 1
    assert f"{second}: not tried" in capsys.readouterr().err


def test_a_connection_lost_between_two_decisions_leaves_no_doubt(
    cli: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first is saved and the others were not tried. Nothing may say it is unknown."""
    first, second, third = cli.propose("One"), cli.propose("Two"), cli.propose("Three")

    def then_cut(conn: Conn, *rest: Any) -> Outcome:
        outcome = approve(conn, *rest)
        with cli.settings.connect(SUPERUSER, autocommit=True) as other:
            other.execute("select pg_terminate_backend(%s, 5000)", (conn.info.backend_pid,))
        return outcome

    monkeypatch.setattr(review, "approve", then_cut)
    assert main(["approve", str(first), str(second), str(third), "--as", "ann"]) == 1
    said = capsys.readouterr()
    assert said.out.startswith(f"{first}: applied")
    assert said.err.splitlines() == [
        "error: the database connection was lost",
        f"error: {second}: not tried",
        f"error: {third}: not tried",
    ]
    assert [cli.status(p) for p in (first, second, third)] == ["applied", "pending", "pending"]
    (error,) = [
        e
        for path in cli.traces.glob("*/*.jsonl")
        for e in read_trace(path)
        if isinstance(e, ErrorEvent)
    ]
    assert (error.where, error.message) == ("redoubt approve", "the database connection was lost")


def test_a_refused_password_is_a_failed_connection(
    cli: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REDOUBT_APP_PASSWORD", "wrong-SECRET")
    assert main(["proposals", "--as", "ann"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error: could not connect to the database: ")
    assert "password authentication failed" in err and "SECRET" not in err
    (path,) = cli.traces.glob("*/*.jsonl")
    assert "password" not in path.read_text()


def test_a_commands_connection_commits_and_rolls_back(cli: World) -> None:
    rename = "update account set name = %s where id = %s"
    with command_connection("test", cli.traces, autocommit=False) as conn:
        conn.execute(rename, ("Kept", cli.account))
    assert conn.closed and cli.account_name() == "Kept"
    with (
        pytest.raises(KeyError),
        command_connection("test", cli.traces, autocommit=False) as conn,
    ):
        conn.execute(rename, ("Lost", cli.account))
        raise KeyError
    assert conn.closed and cli.account_name() == "Kept"


def test_only_a_trace_failure_is_reported_as_one(
    cli: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal = cli.propose()
    blocked = cli.traces / "a-file"
    blocked.write_text("")
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(blocked))
    assert main(["approve", str(proposal), "--as", "ann"]) == 1
    assert "is unchanged" in capsys.readouterr().err
    cli.assert_untouched()

    def closed_terminal() -> int:
        raise BrokenPipeError

    with pytest.raises(BrokenPipeError):  # not dressed up as "the proposal is unchanged"
        review._with_errors(closed_terminal)  # pyright: ignore[reportPrivateUsage]


def test_a_damaged_decision_trace_does_not_hide_later_ones(world: World) -> None:
    proposal = world.propose()
    world.approve(proposal, world.viewer)
    (first,) = world.traces.glob(f"*/approval-{proposal}-*.jsonl")
    first.write_text('{"v": 1, "ru')
    world.approve(proposal, world.owner)
    out, err = io.StringIO(), io.StringIO()
    assert show_trace(world.traces, str(proposal), out, err) == 1
    assert "applied=True" in out.getvalue()
    assert "not a valid trace" in err.getvalue()
