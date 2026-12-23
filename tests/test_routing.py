"""Which model answers, and what it may use. Design sections 4 and 10.

Real database, `run_question` as the command runs it. The cloud is a fake transport: no test can
reach the network, and each records whether anything would have left.
"""

import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import httpx
import psycopg
import pytest
from fakes import FakeProvider, Ran, answer, calls, make_agent, make_context, make_pack, make_tools
from household_finance.spend import build_pack
from psycopg.rows import TupleRow

import redoubt.cli
import redoubt.providers.mlx_local
from redoubt.agents import AgentSpec, PackSpec, Registry, RegistryError, RoutingPolicy
from redoubt.ask import identify, run_question
from redoubt.cli import main
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import SUPERUSER, DbSettings
from redoubt.loop import RunResult
from redoubt.members import find_member
from redoubt.messages import SystemMessage, UserMessage
from redoubt.providers.base import ChatRequest, ModelOutputError, ProviderError, Usage
from redoubt.providers.cohere_api import MAX_REPLY_BYTES, URL, CohereProvider, api_provider
from redoubt.routing import Router, usage
from redoubt.trace import Blocked, BudgetEvent, ErrorEvent, RouteEvent, read_trace

Conn = psycopg.Connection[TupleRow]
KEY = "test-key-0123"


def reply(text: str = "from the cloud", finish: str = "COMPLETE", **message: Any) -> dict[str, Any]:
    return {
        "id": "x",
        "finish_reason": finish,
        "message": {"role": "assistant", "content": [{"type": "text", "text": text}], **message},
        "usage": {"billed_units": {}, "tokens": {"input_tokens": 100, "output_tokens": 20}},
    }


BAD_COUNTS: list[dict[str, Any]] = [
    {},
    {"input_tokens": -500_000, "output_tokens": 0},
    {"input_tokens": 1e12, "output_tokens": 0},
    {"input_tokens": "NaN", "output_tokens": 0},
]


class Cloud:
    """Stands where Cohere's server is. `sent` is everything that would have left."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.sent: list[httpx.Request] = []
        self.provider = CohereProvider(KEY, transport=httpx.MockTransport(self.handle))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        entry = self.replies.pop(0) if self.replies else reply()
        if isinstance(entry, Exception):
            raise entry
        return entry if isinstance(entry, httpx.Response) else httpx.Response(200, json=entry)


class World:
    def __init__(self, settings: DbSettings, conn: Conn, admin: Conn, root: Path) -> None:
        self.settings, self.conn, self.admin, self.root = settings, conn, admin, root
        self.one("insert into household (name, data_origin) values ('H', 'synthetic') returning id")
        for name, role in (("ann", "owner"), ("vic", "viewer")):
            self.one(
                "with u as (insert into app_user (display_name) values (%s) returning id)"
                " insert into membership (household_id, user_id, role, api_opt_in)"
                " select h.id, u.id, %s, true from u, household h returning id",
                name,
                role,
            )
        tools = {k: t for k, t in make_tools(Ran()).items() if k == "echo"}
        self.agent = replace(make_agent(tools), routing=RoutingPolicy(("local", "api")))
        self.pack: PackSpec = make_pack(tools, self.agent, supports_synthetic=True)
        self.events: list[Any] = []
        self.local = FakeProvider()

    def one(self, query: str, *params: object) -> Any:
        row = self.admin.execute(query.encode(), params).fetchone()
        return None if row is None else row[0]

    def ask(
        self,
        *local: Any,
        cloud: Cloud | None = None,
        use_api: bool = True,
        agent: AgentSpec | None = None,
        member: str = "ann",
    ) -> RunResult:
        self.local = FakeProvider(*(local or [answer("from the Mac")]))
        result, path = run_question(
            "q",
            agent or self.agent,
            self.pack,
            self.local,
            self.root,
            conn=self.conn,
            caller=identify(self.conn, find_member(self.conn, member), "cli"),
            master_key=b"m" * 32,
            api=None if cloud is None else cloud.provider,
            use_api=use_api,
        )
        self.events = read_trace(path)
        return result

    def spend(self, route: str, tokens: int, member: str = "ann", ago: str = "0 s") -> None:
        """As if used in this member's open session."""
        caller = identify(self.conn, find_member(self.conn, member), "cli")
        self.admin.execute(
            "insert into budget_ledger (membership_id, session_id, agent, route, tokens_in,"
            " tokens_out, at) values (%s, %s, 'a', %s, %s, 0, now() - %s::interval)",
            (caller.membership_id, caller.session_id, route, tokens, ago),
        )

    def routes(self) -> list[tuple[str, str]]:
        return [(e.route, e.reason) for e in self.events if isinstance(e, RouteEvent)]

    def budgets(self) -> list[tuple[str, str, str]]:
        return [(e.route, e.scope, e.action) for e in self.events if isinstance(e, BudgetEvent)]

    def blocks(self) -> list[tuple[str, str]]:
        return [(e.what, e.detail) for e in self.events if isinstance(e, Blocked)]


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


# --- when the cloud may be used ---


def test_the_cloud_answers_when_every_condition_holds(world: World) -> None:
    cloud = Cloud()
    result = world.ask(cloud=cloud)
    assert result.answer == "from the cloud" and result.notices == []
    assert len(cloud.sent) == 1 and world.local.requests == []
    assert world.routes() == [("api", "asked_for")]
    assert world.blocks() == []


def no_opt_in(world: World) -> None:
    world.admin.execute("update membership set api_opt_in = false where role = 'owner'")


def real_data(world: World) -> None:
    world.admin.execute("update household set data_origin = 'real'")


def only_local(world: World) -> None:
    world.agent = replace(world.agent, routing=RoutingPolicy(("local",)))


@pytest.mark.parametrize(
    ("change", "reason"),
    [(no_opt_in, "opt_in=false"), (real_data, "data_origin=real"), (only_local, "agent")],
)
def test_nothing_leaves_if_one_condition_fails(
    world: World, change: Callable[[World], None], reason: str
) -> None:
    change(world)
    cloud = Cloud()
    result = world.ask(cloud=cloud)
    assert cloud.sent == []
    assert result.answer == "from the Mac"
    assert world.routes() == [("local", f"api_disabled:{reason}")]
    assert world.blocks() == [("cloud", reason)]
    assert "The cloud model is not used" in result.notices[0]


def test_nothing_leaves_unless_it_was_asked_for(world: World) -> None:
    cloud = Cloud()
    result = world.ask(cloud=cloud, use_api=False)
    assert cloud.sent == [] and result.answer == "from the Mac"
    assert world.routes() == [("local", "agent_default")]


def test_without_a_key_the_local_model_answers(world: World) -> None:
    result = world.ask(cloud=None)
    assert result.answer == "from the Mac"
    assert world.routes() == [("local", "api_disabled:no_key")]


def test_an_import_of_real_data_stops_it_partway(world: World) -> None:
    """The first call may go. After it, and before the second, the household becomes real."""

    class Turning(Cloud):
        def handle(self, request: httpx.Request) -> httpx.Response:
            real_data(world)
            return super().handle(request)

    call = {
        "id": "1",
        "type": "function",
        "function": {"name": "echo", "arguments": '{"text":"a"}'},
    }
    cloud = Turning(reply("", "TOOL_CALL", tool_calls=[call]))
    result = world.ask(cloud=cloud)
    assert len(cloud.sent) == 1
    assert result.answer == "from the Mac" and len(world.local.requests) == 1
    assert [r for r, _ in world.routes()] == ["api", "local"]


def test_a_viewer_decides_for_themselves(world: World) -> None:
    world.admin.execute("update membership set api_opt_in = false where role = 'viewer'")
    cloud = Cloud()
    world.ask(cloud=cloud, member="vic")
    assert cloud.sent == []
    world.ask(cloud=cloud, member="ann")
    assert len(cloud.sent) == 1


def test_the_finance_agents_that_may_use_it(world: World) -> None:
    routes = {a.name: a.routing.routes for a in build_pack(world.settings).agents}
    assert {name for name, allowed in routes.items() if "api" in allowed} == {"spend_analyst"}


# --- caps ---


def test_the_cloud_warns_then_steps_down_to_the_mac(world: World) -> None:
    world.spend("api", 15_999)
    assert world.ask(cloud=Cloud()).notices == []  # under 80%, then 16,119 used
    warned = world.ask(cloud=Cloud())
    assert warned.answer == "from the cloud"
    assert warned.notices == ["81% of this session's cloud model tokens are used."]
    assert world.budgets() == [("api", "session", "warn")]
    world.spend("api", 4_000)
    cloud = Cloud()
    result = world.ask(cloud=cloud)
    assert cloud.sent == [] and result.answer == "from the Mac"
    assert world.budgets() == [("api", "session", "degrade")]
    assert world.routes() == [("local", "degraded:api_budget_exhausted")]
    assert "its token budget is used up" in result.notices[0]


def test_the_mac_steps_down_to_rules(world: World) -> None:
    world.spend("local", 99_999)
    assert world.ask(use_api=False).answer == "from the Mac"
    result = world.ask(use_api=False)
    assert (result.stop_reason, result.rules_only) == ("budget_exhausted", True)
    assert world.local.requests == []
    assert world.routes() == [("rules", "degraded:local_budget_exhausted")]
    assert world.blocks() == [("budget", "token budget used up")]


def test_from_the_cloud_all_the_way_to_rules(world: World) -> None:
    world.spend("local", 100_000)
    world.spend("api", 20_000)
    cloud = Cloud()
    result = world.ask(cloud=cloud)
    assert result.rules_only and cloud.sent == [] and world.local.requests == []
    assert "Using the local model" not in "".join(result.notices)
    assert "used up too" in result.notices[-1]


def test_it_is_checked_before_every_call_not_once(world: World) -> None:
    world.spend("local", 99_990)
    echo = ("echo", '{"text": "hi"}')
    result = world.ask(calls(echo), answer(), use_api=False)
    assert result.stop_reason == "budget_exhausted"
    assert len(world.local.requests) == 1


def test_a_month_outlives_a_session_but_not_the_month(world: World) -> None:
    world.spend("api", 200_000)
    world.admin.execute("update session set ended_at = now()")
    cloud = Cloud()
    world.ask(cloud=cloud)
    assert cloud.sent == []
    assert world.budgets() == [("api", "month", "degrade")]
    world.admin.execute("update budget_ledger set at = at - interval '32 days'")
    world.ask(cloud=cloud)
    assert len(cloud.sent) == 1


def test_a_new_session_starts_at_nothing(world: World) -> None:
    world.spend("local", 100_000)
    world.admin.execute("update session set ended_at = now()")
    assert world.ask(use_api=False).stop_reason == "answered"


def test_members_and_routes_are_counted_apart(world: World) -> None:
    world.spend("local", 100_000, member="vic")
    world.spend("api", 200_000, member="vic")  # over the month's cap as well
    world.spend("local", 20_000)
    cloud = Cloud()
    world.ask(cloud=cloud)
    assert len(cloud.sent) == 1
    world.spend("api", 20_000)
    assert world.ask(cloud=cloud).answer == "from the Mac"


def test_every_call_is_in_the_ledger_even_one_that_could_not_be_read(world: World) -> None:
    bad = ModelOutputError("truncated", "cut off", "raw")
    bad.usage = Usage(tokens_in=7, tokens_out=3)
    late = ProviderError("too slow")
    late.usage = Usage(tokens_in=1, tokens_out=1)
    world.ask(bad, answer(), use_api=False)
    world.ask(late, use_api=False)
    rows = world.admin.execute(
        "select route, tokens_in, tokens_out, run_id is not null and agent = 'helper'"
        " from budget_ledger order by id"
    ).fetchall()
    assert rows == [
        ("local", 7, 3, True),
        ("local", 10, 5, True),
        ("local", 1, 1, True),
    ]
    assert world.one("select tokens_in from run order by started_at limit 1") == 17


def test_the_app_cannot_edit_what_was_used(world: World) -> None:
    for statement in ("delete from budget_ledger", "update budget_ledger set tokens_in = 0"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            world.conn.execute(statement.encode())


@pytest.mark.parametrize("table", ["budget_ledger", "budget_cap"])
def test_a_budget_that_cannot_be_read_is_not_room_to_spare(world: World, table: str) -> None:
    world.admin.execute(f"revoke select on {table} from redoubt_app".encode())
    cloud = Cloud()
    result = world.ask(cloud=cloud)
    assert result.stop_reason == "error" and "could not check the token budget" in str(result.error)
    assert cloud.sent == [] and world.local.requests == []


def test_a_call_that_cannot_be_counted_ends_the_run(world: World) -> None:
    world.admin.execute("revoke insert on budget_ledger from redoubt_app")
    echo = ("echo", '{"text": "hi"}')
    result = world.ask(calls(echo), answer(), use_api=False)
    assert result.stop_reason == "error" and len(world.local.requests) == 1


# --- when the cloud fails ---


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(429, text="slow down"),
        httpx.Response(401, text=f"bad key {KEY}"),
        httpx.Response(302, headers={"location": "https://evil.example/"}),
        httpx.Response(200, text=f"not json {KEY}"),
        reply("x", "ERROR"),
        *[{**reply(), "usage": {"tokens": t}} for t in BAD_COUNTS],
        httpx.Response(200, content=json.dumps(reply()).encode() + b" " * MAX_REPLY_BYTES),
        httpx.ConnectError(f"no route for {KEY}"),
        httpx.ReadTimeout("slow"),
    ],
)
def test_the_mac_takes_over_once_and_the_key_is_never_shown(world: World, failure: Any) -> None:
    cloud = Cloud(failure)
    result = world.ask(cloud=cloud)
    assert result.answer == "from the Mac"
    assert len(cloud.sent) == 1 and str(cloud.sent[0].url) == URL  # not asked twice, not elsewhere
    assert world.routes() == [("api", "asked_for"), ("local", "degraded:api_failed")]
    assert "the request failed" in result.notices[0]
    (error,) = [e for e in world.events if isinstance(e, ErrorEvent)]
    assert error.recoverable
    # Counted, as a guess or as the server said, and never as less than nothing.
    assert world.one("select min(tokens_in) from budget_ledger where route = 'api'") > 0
    assert KEY not in "".join(e.model_dump_json() for e in world.events) + str(result)


def test_if_the_mac_fails_too_only_rules_are_left(world: World) -> None:
    result = world.ask(ProviderError("out of memory"), cloud=Cloud(httpx.ConnectError("x")))
    assert result.stop_reason == "error" and result.rules_only
    assert [r for r, _ in world.routes()] == ["api", "local", "rules"]
    assert [e.recoverable for e in world.events if isinstance(e, ErrorEvent)][:2] == [True, False]


def test_a_cut_off_reply_is_repaired_once_and_counted(world: World) -> None:
    world.ask(cloud=Cloud(reply("half", "MAX_TOKENS")))
    assert world.one("select sum(tokens_in) from budget_ledger where route = 'api'") == 200


# --- the provider ---


def test_what_is_sent(world: World) -> None:
    cloud = Cloud()
    world.ask(cloud=cloud)
    request = cloud.sent[0]
    body = json.loads(request.content)
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in request.content.decode()
    assert set(body) == {"model", "messages", "tools", "temperature", "max_tokens"}
    assert [m["role"] for m in body["messages"]] == ["system", "user"]


def test_the_clouds_call_ids_are_not_used() -> None:
    call = {"id": "../../x", "type": "function", "function": {"name": "a", "arguments": "{}"}}
    cloud = Cloud(reply("", "TOOL_CALL", tool_calls=[call, call]))
    request = ChatRequest(messages=[SystemMessage(content="s"), UserMessage(content="u")], tools=[])
    message = cloud.provider.chat(request).message
    assert message.content is None and message.tool_calls is not None
    ids = [c.id for c in message.tool_calls]
    assert len(set(ids)) == 2 and all(i.startswith("call_") for i in ids)


def test_a_reply_that_drips_is_stopped() -> None:
    ticks = iter(range(0, 1000, 10))
    provider = CohereProvider(
        KEY,
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply())),
        clock=lambda: next(ticks),
    )
    request = ChatRequest(messages=[UserMessage(content="u")], tools=[], timeout_seconds=5)
    with pytest.raises(ProviderError, match="ran past"):
        provider.chat(request)


def test_a_proxy_in_the_environment_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []
    real = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        seen.append(kwargs["trust_env"])
        return real(**kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    Cloud().provider.chat(ChatRequest(messages=[UserMessage(content="u")], tools=[]))
    assert seen == [False]


def test_a_key_that_could_not_be_a_header_is_no_key() -> None:
    assert api_provider({}) is None
    assert api_provider({"COHERE_API_KEY": "  "}) is None
    assert api_provider({"COHERE_API_KEY": "a\nb"}) is None
    assert api_provider({"COHERE_API_KEY": "abc"}) is not None


# --- the commands ---


def test_the_budget_command(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    def run(*args: str, who: str = "ann") -> tuple[int, str]:
        code = main([*args, "--as", who])
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    world.spend("local", 50_000)
    code, text = run("budget")
    assert code == 0
    assert "Local model, this session: 50,000 of 100,000 tokens (50%)" in text
    assert "Local model, this month: 50,000 (no cap)" in text
    assert run("budget", "--set", "local", "--session", "50000", who="vic")[0] == 1
    assert world.one("select count(*) from budget_cap") == 0
    assert run("budget", "--set", "local", "--session", "50000")[0] == 0
    assert world.ask(use_api=False).stop_reason == "budget_exhausted"
    assert run("budget", "--set", "local", "--session", "default")[0] == 0
    assert world.ask(use_api=False).stop_reason == "answered"
    assert run("budget", "--set", "api", "--month", "0", "--for", "vic")[0] == 0
    cloud = Cloud()
    world.ask(cloud=cloud, member="vic")
    assert cloud.sent == []
    assert run("budget", "--session", "5")[0] == 1
    assert run("budget", "--set", "api")[0] == 1


def test_the_cloud_command(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    query = "select api_opt_in from membership where role = 'viewer'"
    assert main(["cloud", "off", "--as", "vic"]) == 0
    assert world.one(query) is False
    assert main(["cloud", "on", "--as", "vic"]) == 0
    assert world.one(query) is True
    assert "send that one question to Cohere" in capsys.readouterr().out
    real_data(world)
    assert main(["cloud", "status", "--as", "vic"]) == 0
    assert "nothing will be sent" in capsys.readouterr().out
    traces = "".join(p.read_text() for p in world.root.glob("*/*.jsonl"))
    assert "turned the cloud model on" in traces


def test_ask_answers_from_rules_when_no_model_may_be_used(
    world: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_: Any) -> Any:
        raise AssertionError("the model was called")

    monkeypatch.setattr(redoubt.providers.mlx_local.MlxProvider, "chat", never)
    world.spend("local", 100_000)
    main(["ask", "How much did I spend in total in 2026?", "--model-sql", "--as", "ann"])
    captured = capsys.readouterr()
    assert "the token budget is used up" in captured.err
    assert "this answer is from fixed rules" in captured.out
    assert "2026" in captured.out.split("fixed rules")[1]


def test_ask_with_the_cloud_and_no_key_says_so(
    world: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COHERE_API_KEY", "")
    monkeypatch.setattr(
        redoubt.providers.mlx_local.MlxProvider,
        "chat",
        lambda *_: FakeProvider(answer()).chat(_[1]),
    )
    main(["ask", "How much?", "--route", "api", "--as", "ann"])
    assert "COHERE_API_KEY is not set" in capsys.readouterr().out


def test_only_route_api_asks_the_cloud(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[bool] = []

    def ran(*_: Any, **kwargs: Any) -> Any:
        asked.append(kwargs["use_api"])
        raise OSError("stop here")

    monkeypatch.setattr(redoubt.cli, "run_question", ran)
    for flags in (["--route", "local"], ["--model-sql"], ["--route", "api"]):
        main(["ask", "q", *flags, "--as", "ann"])
    assert asked == [False, False, True]


def test_the_month_starts_at_midnight_utc(world: World) -> None:
    """Whatever time zone the database is in."""
    member = find_member(world.conn, "ann").id
    world.spend("api", 5)
    world.admin.execute(
        "update budget_ledger set at = date_trunc('month', now() at time zone 'utc')"
        " at time zone 'utc'"
    )
    for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago"):
        world.conn.execute(f"set time zone '{zone}'".encode())
        assert usage(world.conn, member, None, "api")[1].used == 5
        world.admin.execute("update budget_ledger set at = at - interval '1 second'")
        assert usage(world.conn, member, None, "api")[1].used == 0
        world.admin.execute("update budget_ledger set at = at + interval '1 second'")


def test_a_warning_is_given_once_a_run(world: World) -> None:
    world.spend("local", 85_000)
    echo = ("echo", '{"text": "hi"}')
    result = world.ask(calls(echo), calls(echo), answer(), use_api=False)
    assert result.stop_reason == "answered"
    assert len(result.notices) == 1 and len(world.budgets()) == 1


def test_changes_to_caps_are_traced(world: World) -> None:
    def traces() -> str:
        return "".join(p.read_text() for p in world.root.glob("*/*.jsonl"))

    main(["budget", "--set", "api", "--month", "7", "--as", "vic"])
    assert "only an owner may set a cap" in traces()
    main(["budget", "--set", "api", "--month", "7", "--as", "ann"])
    assert "set api caps of" in traces()


def test_a_provider_must_be_for_its_route(world: World) -> None:
    with pytest.raises(ValueError, match="wrong route"):
        Router(
            world.conn, world.agent, make_context(), cast(Any, None), cast(Any, Cloud().provider)
        )


def test_no_time_left_sends_nothing() -> None:
    cloud = Cloud()
    request = ChatRequest(messages=[UserMessage(content="u")], tools=[], timeout_seconds=0)
    with pytest.raises(ProviderError, match="no time left"):
        cloud.provider.chat(request)
    assert cloud.sent == []


def test_an_agent_must_be_able_to_step_down() -> None:
    tools = make_tools(Ran())
    agent = replace(make_agent(tools), routing=RoutingPolicy(("api",)))
    with pytest.raises(RegistryError, match="local route"):
        Registry().add_pack(make_pack(tools, agent, supports_synthetic=True))
