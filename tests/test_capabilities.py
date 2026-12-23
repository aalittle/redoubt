"""Capability tokens, sessions, and proposals made by an agent's run.

Every run here goes through `run_question`, as `redoubt ask` does, against a real database as
redoubt_app. Only the model is scripted. The tool and the kind are made up.
"""

import base64
import hmac
import io
import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fakes import FakeProvider, answer, calls
from psycopg import errors
from psycopg.rows import TupleRow
from pydantic import BaseModel, ConfigDict, field_validator

import redoubt.ask
from redoubt.access import RunAccess
from redoubt.agents import AgentSpec, AnyTool, PackSpec
from redoubt.approvals import (
    AgentRun,
    ApplyContext,
    Change,
    ProposalError,
    ProposalKind,
    approve,
    create_proposal,
    list_pending,
)
from redoubt.ask import Caller, identify, report, run_question
from redoubt.capabilities import LIFETIME, Token, check, mint, renew, revoke, token_key
from redoubt.cli import main
from redoubt.db.audit import AuditError, audit_database
from redoubt.db.bootstrap import APP_ROLE, OWNER_ROLE
from redoubt.db.packs import discover_packs
from redoubt.db.settings import SUPERUSER, DbSettings
from redoubt.loop import RunResult
from redoubt.members import find_member
from redoubt.messages import AssistantMessage
from redoubt.providers.base import ChatRequest, ChatResponse
from redoubt.routing import Router
from redoubt.sessions import end_sessions, open_session
from redoubt.signing import derive_key
from redoubt.tools import Proposal, Role, Tool, ToolContext, ToolError, ToolResult
from redoubt.trace import (
    Blocked,
    CapabilityCheck,
    CapabilityToken,
    ErrorEvent,
    InjectionCheck,
    Notice,
    ProposalEvent,
    RunEnd,
    ToolResultEvent,
    TraceError,
    TraceEvent,
    TraceWriter,
    read_trace,
)

Conn = psycopg.Connection[TupleRow]
MASTER = b"m" * 32
KEY = token_key(MASTER)
OWNERS: frozenset[Role] = frozenset({"owner"})
EVERYONE: frozenset[Role] = frozenset({"owner", "viewer"})


class Rename(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


class Note(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


def apply_rename(conn: Conn, _: ApplyContext, payload: Rename) -> list[Change]:
    conn.execute("update account set name = %s", (payload.name,))
    return [Change("account", "1", None, {"name": payload.name})]


def apply_note(conn: Conn, context: ApplyContext, payload: Note) -> list[Change]:
    return [Change("note", str(context.proposed_by), None, {"hash": "x"})]


KINDS = {
    "rename": ProposalKind("rename", Rename, "household", apply_rename),
    "note": ProposalKind("note", Note, "membership", apply_note),
}


class World:
    def __init__(self, settings: DbSettings, conn: Conn, root: Path) -> None:
        self.settings, self.conn, self.root = settings, conn, root
        self.ran: list[str] = []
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
        self.one(
            "insert into account (household_id, name, kind) values (%s, 'Old', 'other')"
            " returning id",
            household,
        )
        self.tools = self.make_tools()
        self.events: list[TraceEvent] = []
        self.text = ""

    def one(self, query: str, *params: object) -> Any:
        row = self.conn.execute(query.encode(), params).fetchone()
        assert row is not None
        return row[0]

    def make_tools(self) -> dict[str, AnyTool]:
        def look(_: ToolContext, args: Note) -> ToolResult:
            self.ran.append("look")
            return ToolResult(data={"seen": args.text})

        def rename(_: ToolContext, args: Rename) -> Proposal:
            self.ran.append("rename")
            return Proposal("rename", {"name": args.name}, "tidier\x1b[2J", affected_rows=1)

        def note(_: ToolContext, args: Note) -> Proposal:
            self.ran.append("note")
            return Proposal("note", {"text": args.text}, f"because {args.text}")

        def bad(_: ToolContext, args: Note) -> Proposal:
            self.ran.append("bad")
            return Proposal("rename", {"nonsense": args.text}, "r")

        tools: list[AnyTool] = [
            Tool("look", "Look.", Note, "read", "household", EVERYONE, look),
            Tool("rename", "Rename.", Rename, "propose_write", "household", OWNERS, rename),
            Tool("note", "Note.", Note, "propose_write", "membership", EVERYONE, note, True),
            Tool("bad", "Bad.", Note, "propose_write", "household", OWNERS, bad),
        ]
        return {tool.name: tool for tool in tools}

    def caller(self, name: str = "ann") -> Caller:
        return identify(self.conn, find_member(self.conn, name), "cli")

    def context(self, caller: Caller | None = None, **changes: Any) -> ToolContext:
        """Someone in a run that has begun."""
        caller = caller or self.caller()
        context = ToolContext(
            run_id=uuid4(),
            session_id=caller.session_id,
            membership_id=caller.membership_id,
            role=caller.role,
            agent="helper",
            pack="notes",
        )
        context = replace(context, **changes)
        self.conn.execute(
            "insert into run (id, session_id, agent, trace_path) values (%s, %s, %s, '')"
            " on conflict do nothing",
            (context.run_id, context.session_id, context.agent),
        )
        return context

    def running(self) -> ToolContext:
        """The run in progress, for a token made while it works."""
        ann = self.caller()
        run = self.one("select id from run where agent = 'helper' order by started_at limit 1")
        return self.context(ann, run_id=run)

    def ask(self, provider: FakeProvider, caller: Caller | None = None) -> RunResult:
        agent = AgentSpec("helper", "notes", "A test agent.", "Help.", frozenset(self.tools))
        pack = PackSpec(
            "notes",
            "notes_read",
            tools=list(self.tools.values()),
            proposal_kinds=list(KINDS.values()),
            agents=[agent],
        )
        result, path = run_question(
            "q",
            agent,
            pack,
            provider,
            self.root,
            conn=self.conn,
            caller=caller or self.caller(),
            master_key=MASTER,
        )
        self.path, self.events, self.text = path, read_trace(path), path.read_text()
        return result

    def of[T](self, kind: type[T]) -> list[T]:
        return [event for event in self.events if isinstance(event, kind)]

    def tokens(self, action: str) -> set[str]:
        return {e.tool for e in self.of(CapabilityToken) if e.action == action}

    def live_tokens(self) -> int:
        return self.one("select count(*) from capability_token where revoked_at is null")


@pytest.fixture
def world(built_settings: DbSettings, tmp_path: Path) -> Iterator[World]:
    with built_settings.connect(APP_ROLE, autocommit=True) as conn:
        yield World(built_settings, conn, tmp_path / "traces")


def call(tool: str, **arguments: str) -> AssistantMessage:
    return calls((tool, json.dumps(arguments)))


RENAME = call("rename", name="New")


class Meanwhile(FakeProvider):
    """A model during whose turn something else happens."""

    def __init__(self, act: Callable[[], None], *script: AssistantMessage) -> None:
        super().__init__(*script)
        self.act = act

    def chat(self, request: ChatRequest) -> ChatResponse:
        self.act()
        return super().chat(request)


@pytest.fixture
def access(monkeypatch: pytest.MonkeyPatch) -> list[RunAccess]:
    """The RunAccess each run makes, so a test can tamper with the tokens it holds."""
    made: list[RunAccess] = []

    class Watched(RunAccess):
        def __init__(self, *args: Any) -> None:
            super().__init__(*args)
            made.append(self)

    monkeypatch.setattr(redoubt.ask, "RunAccess", Watched)
    return made


def swap(access: list[RunAccess], tool: str, token: Token) -> None:
    access[-1]._tokens[tool] = token  # pyright: ignore[reportPrivateUsage]


def held(access: list[RunAccess], tool: str) -> Token:
    return access[-1]._tokens[tool]  # pyright: ignore[reportPrivateUsage]


# --- a proposal from a run ---


def test_a_runs_proposal_is_stored_with_its_run_and_token_and_can_be_approved(world: World) -> None:
    result = world.ask(FakeProvider(RENAME))
    assert result.stop_reason == "awaiting_approval" and world.ran == ["rename"]
    row = world.conn.execute(
        "select id, run_id, capability_jti, proposed_by, agent, tool, status, reason from proposal"
    ).fetchall()
    caller = world.caller()
    (issued,) = [
        e.jti for e in world.of(CapabilityToken) if (e.action, e.tool) == ("issued", "rename")
    ]
    assert row == [
        (
            result.proposals[0].id,
            result.run_id,
            issued,
            caller.membership_id,
            "helper",
            "rename",
            "pending",
            "tidier",
        )
    ]
    assert len(world.of(ProposalEvent)) == 1  # once, by whoever stored it
    assert world.one("select name from account") == "Old"

    (card,) = list_pending(world.conn, KINDS, caller.membership_id)
    assert card.by_model
    done = approve(world.conn, KINDS, card.id, caller.membership_id, world.root)
    assert done.status == "done" and world.one("select name from account") == "New"


def test_the_person_is_told_what_to_do_with_a_proposal(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys

    result = world.ask(FakeProvider(RENAME))
    assert report(result, world.path, sys.stdout, sys.stderr) == 0
    assert f"redoubt approve {result.proposals[0].id}" in capsys.readouterr().out


def test_a_viewers_run_gets_no_token_for_household_changes(world: World) -> None:
    provider = FakeProvider(RENAME, answer())
    world.ask(provider, world.caller("vic"))
    assert world.tokens("withheld") == {"rename", "bad"}
    assert world.tokens("issued") == {"look", "note"}
    assert world.ran == []
    (check,) = world.of(CapabilityCheck)
    assert (check.allowed, check.reason) == (False, "this run holds no token for the tool")
    assert [b.what for b in world.of(Blocked)] == ["capability"]
    tools = world.conn.execute("select distinct tool from capability_token").fetchall()
    assert {t for (t,) in tools} == {"look", "note"}


def test_a_viewer_proposes_only_their_own_data_and_its_text_stays_out_of_the_trace(
    world: World,
) -> None:
    viewer = world.caller("vic")
    result = world.ask(FakeProvider(call("note", text="SECRET")), viewer)
    assert result.stop_reason == "awaiting_approval"
    assert world.one("select proposed_by from proposal") == viewer.membership_id
    assert "SECRET" not in world.text
    assert list_pending(world.conn, KINDS, world.caller("ann").membership_id) == []


def test_a_bad_payload_is_an_error_the_model_may_repair_once(world: World) -> None:
    result = world.ask(FakeProvider(call("bad", text="a"), call("bad", text="b")))
    assert result.stop_reason == "error" and result.proposals == []
    assert world.one("select count(*) from proposal") == 0
    assert [b.what for b in world.of(Blocked)] == ["proposal", "proposal"]


def test_a_private_payload_that_is_refused_stays_out_of_the_trace(world: World) -> None:
    def handler(_: ToolContext, args: Note) -> Proposal:
        return Proposal("note", {"txet": args.text}, args.text)

    world.tools["note"] = replace(world.tools["note"], handler=handler)
    world.ask(FakeProvider(call("note", text="SECRET"), answer()))
    assert [b.what for b in world.of(Blocked)] == ["proposal"]
    assert "SECRET" not in world.text and "txet" not in world.text


# --- what a run may no longer do ---


def flip(text: str) -> str:
    return ("A" if text[0] != "A" else "B") + text[1:]


def forged_signature(world: World, access: list[RunAccess]) -> None:
    token = held(access, "rename")
    head, body, signature = token.text.split(".")
    swap(access, "rename", Token(f"{head}.{body}.{flip(signature)}", token.jti))


def edited_claims(world: World, access: list[RunAccess]) -> None:
    """A real token for `look`, changed to say `rename`."""
    token = held(access, "look")
    head, body, signature = token.text.split(".")
    claims = json.loads(base64.urlsafe_b64decode(body + "=="))
    claims |= {"tool": "rename", "eff": "propose_write"}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    swap(access, "rename", Token(f"{head}.{body}.{signature}", token.jti))


def signed_for_the_cookie(world: World, access: list[RunAccess]) -> None:
    other = derive_key(MASTER, "redoubt/cookie/v1")
    token = mint(world.conn, other, world.running(), world.tools["rename"])
    assert token is not None
    swap(access, "rename", token)


def other_tool(world: World, access: list[RunAccess]) -> None:
    swap(access, "rename", held(access, "look"))


def other_member(world: World, access: list[RunAccess]) -> None:
    token = mint(world.conn, KEY, world.context(world.caller("bo")), world.tools["rename"])
    assert token is not None
    swap(access, "rename", token)


def other_session(world: World, access: list[RunAccess]) -> None:
    ann = world.caller()
    session = open_session(world.conn, ann.membership_id, "web")
    token = mint(world.conn, KEY, world.context(session_id=session), world.tools["rename"])
    assert token is not None
    swap(access, "rename", token)


def other_agent(world: World, access: list[RunAccess]) -> None:
    token = mint(world.conn, KEY, world.context(agent="another"), world.tools["rename"])
    assert token is not None
    swap(access, "rename", token)


def other_run(world: World, access: list[RunAccess]) -> None:
    token = mint(world.conn, KEY, world.context(), world.tools["rename"])
    assert token is not None
    swap(access, "rename", token)


def run_over(world: World, access: list[RunAccess]) -> None:
    world.conn.execute("update run set ended_at = now()")


def revoked(world: World, access: list[RunAccess]) -> None:
    world.conn.execute("update capability_token set revoked_at = now()")


def session_over(world: World, access: list[RunAccess]) -> None:
    world.conn.execute("update session set ended_at = now()")


def session_ended_by_command(world: World, access: list[RunAccess]) -> None:
    end_sessions(world.conn, world.caller().membership_id)


def demoted(world: World, access: list[RunAccess]) -> None:
    world.conn.execute("update membership set role = 'viewer'")


def expired_and_revoked(world: World, access: list[RunAccess]) -> None:
    long_ago = datetime.now(UTC) - 2 * LIFETIME
    token = mint(world.conn, KEY, world.running(), world.tools["rename"], long_ago)
    assert token is not None
    swap(access, "rename", token)
    world.conn.execute("update capability_token set revoked_at = now()")


Attack = Callable[[World, list[RunAccess]], None]
ATTACKS: dict[Attack, str] = {
    forged_signature: "not signed by this harness",
    edited_claims: "not signed by this harness",
    signed_for_the_cookie: "not signed by this harness",
    other_tool: "for another tool",
    other_member: "another member",
    other_session: "another session",
    other_agent: "another agent",
    other_run: "another run",
    run_over: "run has ended",
    revoked: "was revoked",
    session_over: "session has ended",
    session_ended_by_command: "was revoked",
    demoted: "a viewer may not",
    expired_and_revoked: "was revoked",
}


@pytest.mark.parametrize("attack", ATTACKS, ids=lambda a: a.__name__)
def test_a_bad_token_is_refused_before_the_tool_runs(
    world: World, access: list[RunAccess], attack: Attack
) -> None:
    done: list[bool] = []

    def once() -> None:
        if not done:
            done.append(True)
            attack(world, access)

    result = world.ask(Meanwhile(once, RENAME, answer()))
    (event,) = world.of(CapabilityCheck)
    assert not event.allowed and ATTACKS[attack] in event.reason
    assert [b.what for b in world.of(Blocked)] == ["capability"]
    assert world.ran == [] and result.proposals == []
    assert world.one("select count(*) from proposal") == 0


@pytest.mark.parametrize("attack", ATTACKS, ids=lambda a: a.__name__)
def test_a_token_that_goes_bad_while_the_tool_runs_stores_nothing(
    world: World, access: list[RunAccess], attack: Attack
) -> None:
    """The check before the tool passed. The one inside create_proposal must still refuse."""

    def handler(_: ToolContext, args: Rename) -> Proposal:
        attack(world, access)
        return Proposal("rename", {"name": args.name}, "r", 1)

    world.tools["rename"] = replace(world.tools["rename"], handler=handler)
    world.ask(FakeProvider(RENAME, answer()))
    before, *storing = world.of(CapabilityCheck)
    assert before.allowed
    if attack is demoted:  # refused by role, before the token is looked at
        assert not storing and "only an owner" in world.of(Blocked)[0].detail
    else:
        assert [c.allowed for c in storing] == [False] and ATTACKS[attack] in storing[0].reason
    assert world.one("select count(*) from proposal") == 0


def test_a_token_that_only_expired_is_renewed_and_traced(
    world: World, access: list[RunAccess]
) -> None:
    def expire() -> None:
        long_ago = datetime.now(UTC) - 2 * LIFETIME
        token = mint(world.conn, KEY, world.running(), world.tools["rename"], long_ago)
        assert token is not None
        swap(access, "rename", token)

    result = world.ask(Meanwhile(expire, RENAME))
    assert result.stop_reason == "awaiting_approval"
    assert world.tokens("renewed") == {"rename"}
    (renewed,) = [e.jti for e in world.of(CapabilityToken) if e.action == "renewed"]
    assert world.one("select capability_jti from proposal") == renewed


def test_a_token_lives_fifteen_minutes(world: World) -> None:
    context, tool = world.context(), world.tools["look"]
    start = datetime.now(UTC)
    token = mint(world.conn, KEY, context, tool, start)
    assert token is not None

    def at(moment: datetime) -> bool:
        return check(world.conn, KEY, token.text, context, tool, moment).allowed

    assert at(start) and at(start + timedelta(minutes=14, seconds=58))
    assert not at(start + timedelta(minutes=15))
    assert renew(world.conn, KEY, token.text, context, tool, start + LIFETIME) is not None


@pytest.mark.parametrize(
    "text",
    ["", "rdbt1", "rdbt1..", "rdbt1.a.b", "rdbt2.a.b", "é.é.é", "rdbt1.é.é", "rdbt1.a.\ud800"],
)
def test_junk_is_refused_and_does_not_crash(world: World, text: str) -> None:
    result = check(world.conn, KEY, text, world.context(), world.tools["look"])
    assert not result.allowed and result.jti is None


def test_a_token_whose_row_is_gone_is_refused(world: World) -> None:
    context, tool = world.context(), world.tools["look"]
    token = mint(world.conn, KEY, context, tool)
    assert token is not None
    with world.settings.connect(SUPERUSER, autocommit=True) as admin:
        admin.execute("delete from capability_token")
    assert "not in the database" in check(world.conn, KEY, token.text, context, tool).reason


def test_a_token_that_disagrees_with_its_row_is_refused(world: World) -> None:
    """The row is what an audit reads, so the two must say the same."""
    context, tool = world.context(), world.tools["look"]
    token = mint(world.conn, KEY, context, tool)
    assert token is not None
    with world.settings.connect(SUPERUSER, autocommit=True) as admin:
        admin.execute("update capability_token set tool = 'rename'")
    assert "match its record" in check(world.conn, KEY, token.text, context, tool).reason


def test_no_token_for_someone_elses_session(world: World) -> None:
    mixed = world.context(membership_id=world.caller("bo").membership_id)
    assert mint(world.conn, KEY, mixed, world.tools["look"]) is None


def test_the_role_comes_from_the_database_and_not_from_the_caller(world: World) -> None:
    claimed = world.context(world.caller("vic"), role="owner")
    assert mint(world.conn, KEY, claimed, world.tools["rename"]) is None


# --- create_proposal, called directly ---


def propose(world: World, context: ToolContext, token: Token | None, tool: str = "rename") -> UUID:
    run = AgentRun(context, world.tools[tool], None if token is None else token.text, KEY)
    with TraceWriter(world.root / f"{uuid4()}.jsonl", uuid4()) as trace:
        return create_proposal(
            world.conn,
            KINDS,
            trace,
            kind="rename",
            payload={"name": "New"},
            reason="r",
            proposed_by=context.membership_id,
            source=context.agent,
            affected_rows=1,
            run=run,
        )


def test_a_proposal_from_a_run_needs_a_token_and_an_open_run(world: World) -> None:
    context = world.context()
    token = mint(world.conn, KEY, context, world.tools["rename"])
    look = mint(world.conn, KEY, context, world.tools["look"])
    with pytest.raises(ProposalError, match="holds no token"):
        propose(world, context, None)
    with pytest.raises(ProposalError, match="may not propose"):
        propose(world, context, look, "look")  # a real token, for a tool that only reads
    with pytest.raises(ProposalError, match="another run"):
        propose(world, replace(context, run_id=uuid4()), token)
    assert propose(world, context, token)
    world.conn.execute("update run set ended_at = now()")
    with pytest.raises(ProposalError, match="run has ended"):
        propose(world, context, token)
    assert world.one("select count(*) from proposal") == 1


def test_an_expired_token_stores_nothing(world: World) -> None:
    context = world.context()
    old = mint(world.conn, KEY, context, world.tools["rename"], datetime.now(UTC) - LIFETIME)
    with pytest.raises(ProposalError, match="expired"):
        propose(world, context, old)


# --- the end of a run ---


@pytest.mark.parametrize("last", [answer(), RENAME, RuntimeError("bug")], ids=["ok", "ask", "bug"])
def test_no_token_outlives_its_run(world: World, last: AssistantMessage | Exception) -> None:
    result = world.ask(FakeProvider(call("look", text="a"), last))
    assert world.tokens("issued") == world.tokens("revoked") == set(world.tools)
    assert world.live_tokens() == 0
    assert world.events[-1].type == "run_end"
    row = world.conn.execute("select stop_reason, ended_at is null, tokens_in from run").fetchall()
    assert row == [(result.stop_reason, False, 10 if isinstance(last, Exception) else 20)]


def test_an_interrupted_run_still_revokes_its_tokens(world: World) -> None:
    def interrupt() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        world.ask(Meanwhile(interrupt))
    assert world.one("select count(*) from capability_token") == len(world.tools)
    assert world.live_tokens() == 0


def test_the_token_itself_is_never_in_a_trace_or_sent_to_the_model(world: World) -> None:
    provider = FakeProvider(call("look", text="a"), RENAME)
    world.ask(provider)
    assert "rdbt1" not in world.text
    assert "rdbt1" not in "".join(r.model_dump_json() for r in provider.requests)
    token = mint(world.conn, KEY, world.context(), world.tools["look"])
    assert token is not None and "rdbt1" not in repr(token)


def test_a_check_that_cannot_be_done_ends_the_run(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Lost after the call is counted, and before its tool call is checked.
    monkeypatch.setattr(Router, "used", lambda *_: world.conn.close())
    result = world.ask(FakeProvider(RENAME))
    assert result.stop_reason == "error" and world.ran == []
    assert result.error is not None and result.error.startswith("could not check permission: ")
    assert {e.where for e in world.of(ErrorEvent)} == {"access"}
    assert world.events[-1].type == "run_end"


def fail_trace(
    monkeypatch: pytest.MonkeyPatch, broken: Callable[[type[Any], list[type[Any]]], bool]
) -> None:
    """Make the trace refuse the events that `broken` picks, given the ones before."""
    real, before = TraceWriter.emit, list[type[Any]]()

    def emit(self: TraceWriter, event_type: Any, **fields: Any) -> Any:
        if broken(event_type, before):
            raise TraceError("disk full")
        before.append(event_type)
        return real(self, event_type, **fields)

    monkeypatch.setattr(TraceWriter, "emit", emit)


@pytest.mark.parametrize(
    "broken",
    [
        lambda event, before: event is RunEnd,
        lambda event, before: event is ToolResultEvent,
        lambda event, before: event is InjectionCheck,
        lambda event, before: ProposalEvent in before,  # the disk fills up
    ],
    ids=["run_end", "tool_result", "injection_check", "everything after"],
)
def test_a_stored_proposal_is_named_when_the_run_then_fails(
    world: World, monkeypatch: pytest.MonkeyPatch, broken: Any
) -> None:
    fail_trace(monkeypatch, broken)
    result = world.ask(FakeProvider(RENAME))
    assert result.stop_reason == "error" and result.error is not None
    assert str(world.one("select id from proposal")) in result.error
    out, err = io.StringIO(), io.StringIO()
    assert report(result, world.path, out, err) == 1
    assert str(world.one("select id from proposal")) in err.getvalue()


def test_a_token_whose_issue_cannot_be_traced_is_revoked(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    fail_trace(monkeypatch, lambda event, before: event is CapabilityToken)
    assert world.ask(FakeProvider()).stop_reason == "error"
    assert world.one("select count(*) from capability_token") == 1
    assert world.live_tokens() == 0


def test_a_lost_connection_while_storing_is_told_even_after_another_failure(world: World) -> None:
    def handler(_: ToolContext, args: Rename) -> Proposal:
        world.conn.close()
        return Proposal("rename", {"name": args.name}, "r", 1)

    world.tools["rename"] = replace(world.tools["rename"], handler=handler)
    result = world.ask(FakeProvider(call("bad", text="a"), RENAME))
    out, err = io.StringIO(), io.StringIO()
    assert report(result, world.path, out, err) == 1
    assert "could not store the proposal" in err.getvalue()
    assert "may or may not have been saved" in err.getvalue()


# --- private text ---


def test_a_crash_while_storing_private_data_leaves_only_its_type(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Lookup(Note):
        @field_validator("text")
        @classmethod
        def known(cls, value: str) -> str:
            return {"a": "b"}[value]  # pydantic lets a KeyError through, and it quotes the key

    monkeypatch.setitem(KINDS, "note", ProposalKind("note", Lookup, "membership", apply_note))
    result = world.ask(FakeProvider(call("note", text="SECRET")))
    assert result.error == "internal error: KeyError"
    assert "SECRET" not in world.text


def test_private_text_in_an_error_is_not_quoted_by_the_injection_scan(world: World) -> None:
    def handler(_: ToolContext, args: Note) -> Proposal:
        raise ToolError("see https://SECRET.example/")

    world.tools["note"] = replace(world.tools["note"], handler=handler)
    world.ask(FakeProvider(call("note", text="x"), answer()))
    assert "injection" in [b.what for b in world.of(Blocked)]  # it was scanned, and flagged
    assert "SECRET" not in world.text


def test_a_sensitive_tool_keeps_a_household_payload_out_of_the_trace(world: World) -> None:
    world.tools["rename"] = replace(world.tools["rename"], sensitive=True)
    result = world.ask(FakeProvider(call("rename", name="SECRET")))
    assert result.stop_reason == "awaiting_approval"
    assert "SECRET" not in world.text


def test_a_tool_that_proposes_must_be_declared_safely(world: World) -> None:
    with pytest.raises(ValueError, match="only owners"):
        replace(world.tools["rename"], roles=EVERYONE)
    with pytest.raises(ValueError, match="must be sensitive"):
        replace(world.tools["note"], sensitive=False)


def test_a_household_tool_cannot_propose_a_members_own_data(world: World) -> None:
    def handler(_: ToolContext, args: Rename) -> Proposal:
        return Proposal("note", {"text": args.name}, "r")

    world.tools["rename"] = replace(world.tools["rename"], handler=handler)
    world.ask(FakeProvider(RENAME, answer()))
    assert world.one("select count(*) from proposal") == 0
    assert "household data may not propose a membership" in world.of(Blocked)[0].detail


# --- locks, and the exact format ---


def test_a_token_cannot_be_revoked_between_its_check_and_the_write(world: World) -> None:
    context, tool = world.context(), world.tools["rename"]
    token = mint(world.conn, KEY, context, tool)
    assert token is not None
    with world.settings.connect(APP_ROLE, autocommit=True) as other:
        other.execute("set lock_timeout = '200ms'")
        with world.conn.transaction():
            assert check(world.conn, KEY, token.text, context, tool).allowed
            with pytest.raises(errors.LockNotAvailable):
                revoke(other, [token.jti])
        revoke(other, [token.jti])
    assert not check(world.conn, KEY, token.text, context, tool).allowed


def test_no_token_from_a_session_that_ended_or_is_ending(world: World) -> None:
    context, tool = world.context(), world.tools["look"]
    with world.settings.connect(APP_ROLE) as other:
        other.execute("update session set ended_at = now()")
        world.conn.execute("set lock_timeout = '200ms'")
        with pytest.raises(errors.LockNotAvailable):  # it waits to see how that turns out
            mint(world.conn, KEY, context, tool)
        other.commit()
    assert mint(world.conn, KEY, context, tool) is None


def test_ending_sessions_is_all_or_nothing(world: World) -> None:
    context = world.context()
    token = mint(world.conn, KEY, context, world.tools["look"])
    assert token is not None
    with world.settings.connect(APP_ROLE) as other:
        assert check(other, KEY, token.text, context, world.tools["look"]).allowed  # holds a lock
        world.conn.execute("set lock_timeout = '200ms'")
        with pytest.raises(errors.LockNotAvailable):
            end_sessions(world.conn, context.membership_id)
    assert world.one("select ended_at is null from session where id = %s", context.session_id)


def test_a_token_is_for_one_effect(world: World) -> None:
    context, tool = world.context(), world.tools["look"]
    token = mint(world.conn, KEY, context, tool)
    assert token is not None
    other = replace(tool, effect="exec")
    assert "another tool" in check(world.conn, KEY, token.text, context, other).reason


def test_only_an_expired_token_can_be_renewed(world: World) -> None:
    context, tool = world.context(), world.tools["look"]
    token = mint(world.conn, KEY, context, tool)
    assert token is not None
    later = datetime.now(UTC) + LIFETIME
    assert renew(world.conn, KEY, token.text, context, tool, later) is not None
    revoke(world.conn, [token.jti])
    assert renew(world.conn, KEY, token.text, context, tool, later) is None


def test_the_format_is_the_one_in_the_design(world: World) -> None:
    token = mint(world.conn, KEY, world.context(), world.tools["look"])
    assert token is not None
    prefix, body, signature = token.text.split(".")
    made = hmac.new(KEY, f"rdbt1.{body}".encode(), "sha256").digest()  # the prefix is signed too
    assert prefix == "rdbt1"
    assert signature == base64.urlsafe_b64encode(made).decode().rstrip("=")


def test_a_run_proposes_only_as_itself(world: World) -> None:
    context = world.context()
    token = mint(world.conn, KEY, context, world.tools["rename"])
    assert token is not None
    run = AgentRun(context, world.tools["rename"], token.text, KEY)
    who: dict[str, Any] = {"proposed_by": context.membership_id, "source": "helper"}
    for wrong in ({"proposed_by": world.caller("bo").membership_id}, {"source": "another"}):
        with (
            TraceWriter(world.root / f"{uuid4()}.jsonl", uuid4()) as trace,
            pytest.raises(ValueError, match="own member and agent"),
        ):
            fields: dict[str, Any] = {"kind": "rename", "payload": {"name": "N"}, "reason": "r"}
            fields |= who | wrong
            create_proposal(world.conn, KINDS, trace, **fields, run=run)


def test_a_run_records_where_it_was_asked(world: World) -> None:
    ann = find_member(world.conn, "ann")
    world.ask(FakeProvider(answer()), identify(world.conn, ann, "web"))
    start = world.events[0]
    assert start.type == "run_start" and start.surface == "web"


# --- sessions ---


def test_commands_share_a_session_until_it_is_idle(world: World) -> None:
    member = world.caller().membership_id
    first = open_session(world.conn, member, "cli")
    assert open_session(world.conn, member, "cli") == first
    assert open_session(world.conn, member, "web") != first
    assert open_session(world.conn, world.caller("bo").membership_id, "cli") != first

    def idle(minutes: int) -> UUID:
        world.conn.execute(
            "update session set last_used_at = now() - make_interval(mins => %s) where id = %s",
            (minutes, first),
        )
        return open_session(world.conn, member, "cli")

    assert idle(29) == first
    # Each use starts the 30 minutes again.
    assert world.one(
        "select last_used_at > now() - interval '1 minute' from session where id = %s", first
    )
    assert mint(world.conn, KEY, world.context(), world.tools["look"])
    assert idle(30) != first
    assert world.one("select ended_at is not null from session where id = %s", first)
    assert world.live_tokens() == 0


def test_two_commands_at_once_get_one_session(world: World) -> None:
    from concurrent.futures import ThreadPoolExecutor

    member = find_member(world.conn, "ann").id

    def opening(_: int) -> UUID:
        with world.settings.connect(APP_ROLE, autocommit=True) as conn:
            return open_session(conn, member, "cli")

    with ThreadPoolExecutor(8) as pool:
        assert len(set(pool.map(opening, range(16)))) == 1


def test_opening_a_session_does_not_wait_for_an_import(world: World) -> None:
    member = find_member(world.conn, "ann").id
    with world.settings.connect(APP_ROLE) as other:  # a transaction that stays open
        other.execute(
            "insert into import_batch (imported_by, file_sha256, profile, rows_seen, rows_added,"
            " rows_superseded) values (%s, '', '', 0, 0, 0)",
            (member,),
        )
        world.conn.execute("set lock_timeout = '2s'")
        assert open_session(world.conn, member, "cli")


def test_the_session_end_command(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("REDOUBT_DATABASE", world.settings.database)
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(world.root))
    context = world.context()
    token = mint(world.conn, KEY, context, world.tools["look"])
    bo = world.caller("bo")
    assert token is not None
    assert main(["session", "end", "--as", "ann"]) == 0
    assert "ended 1 session(s) and revoked 1 token(s)" in capsys.readouterr().out
    assert not check(world.conn, KEY, token.text, context, world.tools["look"]).allowed
    assert world.caller("bo") == bo  # someone else's session goes on
    (path,) = world.root.glob("*/*.jsonl")
    assert [type(e) for e in read_trace(path)] == [Notice]


def test_asking_needs_to_know_who_when_there_are_several_members(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("REDOUBT_DATABASE", world.settings.database)
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(world.root))
    assert main(["ask", "total for 2026?"]) == 1
    assert "--as: ann, bo, vic" in capsys.readouterr().err
    main(["ask", "total for 2026?", "--as", "vic"])
    (path,) = world.root.glob("*/*.jsonl")
    start = read_trace(path)[0]
    vic = world.caller("vic")
    assert start.type == "run_start"
    assert (start.membership_id, start.role) == (vic.membership_id, "viewer")
    assert start.session_id == vic.session_id


# --- the record can't be changed ---


@pytest.mark.parametrize(
    "statement",
    [
        "update capability_token set expires_at = now() + interval '1 year'",
        "update capability_token set tool = 'rename'",
        "delete from capability_token",
    ],
)
def test_the_app_cannot_widen_extend_or_remove_a_token(world: World, statement: str) -> None:
    mint(world.conn, KEY, world.context(), world.tools["look"])
    with pytest.raises(errors.InsufficientPrivilege):
        world.conn.execute(statement.encode())


def test_the_audit_notices_if_it_could(world: World) -> None:
    audit_database(world.settings, discover_packs())
    with world.settings.connect(OWNER_ROLE, autocommit=True) as owner:
        owner.execute("grant update (expires_at), delete on capability_token to redoubt_app")
    with pytest.raises(AuditError) as found:
        audit_database(world.settings, discover_packs())
    assert "expires_at" in str(found.value) and "DELETE" in str(found.value)
