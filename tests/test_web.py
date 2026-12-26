"""The web server, attacked the way a hostile page in the same browser would.

Every request goes through `create_app`, the whole production server, as raw HTTP headers.
"""

import base64
import json
import os
import socket
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fakes import FakeProvider, answer, calls
from fastapi.testclient import TestClient
from garden import GardenLetter, GardenScreen, PickingScreen
from household_finance.categorize import _suggest, propose, reject_suggestions  # pyright: ignore[reportPrivateUsage]
from household_finance.importer import import_rows
from household_finance.kinds import KINDS
from household_finance.spend import build_pack
from psycopg.rows import TupleRow
from pydantic import BaseModel, ConfigDict
from starlette.websockets import WebSocketDisconnect
from test_promises_page import judge
from test_review_groups import page

from redoubt.agents import AgentSpec
from redoubt.api import app as app_module
from redoubt.api import command
from redoubt.api.app import Services, create_app
from redoubt.api.guard import COOKIE, Guard, csrf_token, read_cookies
from redoubt.api.promises import PRIVATE_DETAIL, start_of_today
from redoubt.api.session import new_cookie, read_session
from redoubt.api.static import StaticFile, load_static, script_hashes
from redoubt.approvals import (
    Outcome,
    ProposalError,
    ProposalKind,
    approve,
    create_proposal,
    list_decided,
)
from redoubt.ask import WEEK1_MEMBERSHIP, Caller, identify, run_question, run_reading
from redoubt.cli import main
from redoubt.db.bootstrap import APP_ROLE, OWNER_ROLE
from redoubt.db.settings import SUPERUSER, DbSettings
from redoubt.members import list_members
from redoubt.memory import memory_setup
from redoubt.messages import UserMessage
from redoubt.providers.base import ChatRequest, ChatResponse, ProviderError
from redoubt.providers.one_thread import OneThread
from redoubt.query_isolation import QueryResult, QueryTimedOut, _fetch_capped  # pyright: ignore[reportPrivateUsage]
from redoubt.reading import Reader, Reading, ReadingField
from redoubt.signing import derive_key
from redoubt.surface import Screen, SurfaceError
from redoubt.trace import (
    Blocked,
    ErrorEvent,
    ModelCall,
    Notice,
    ProposalEvent,
    RouteEvent,
    RunEnd,
    RunStart,
    TraceError,
    TraceWriter,
    approval_trace_path,
    read_trace,
    trace_path,
)

PORT = 8321
HERE = f"http://127.0.0.1:{PORT}"
KEY = b"k" * 32
FILE = b"""\
2026-12-01\tFRESH MART #1 TORONTO\t40.00\t\t4500********0000
2026-12-02\tFRESH MART #2 TORONTO\t2.50\t\t4500********0000
2026-12-03\t<img src=x onerror=alert(1)> ![x](https://evil.example/)\t7.25\t\t4500********0000
"""
IMPORT = {
    "data": base64.b64encode(FILE).decode(),
    "values": {"account": "Visa", "kind": "credit", "profile": "card_debit_credit"},
}


class OwnNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


OWN_NOTE = ProposalKind("own_note", OwnNote, "membership", lambda *_: [])


class Browser:
    """A browser tab with our page open: it holds the cookie and sends what our frontend sends."""

    def __init__(self, app: Guard) -> None:
        self.http = TestClient(app, base_url=HERE, raise_server_exceptions=False)
        self.csrf = ""
        self.reload()

    def reload(self) -> dict[str, Any]:
        session = self.http.get("/api/session").json()
        self.csrf = session["csrf"]
        return session

    def headers(self) -> dict[str, str]:
        return {"origin": HERE, "x-csrf-token": self.csrf, "sec-fetch-site": "same-origin"}

    def post(self, path: str, body: object = None) -> Any:
        return self.http.post(path, json=body or {}, headers=self.headers())

    def become(self, member: str) -> None:
        reply = self.post("/api/session", {"member": member})
        assert reply.status_code == 200
        self.csrf = reply.json()["csrf"]


class World:
    def __init__(self, settings: DbSettings, conn: psycopg.Connection[TupleRow], root: Path):
        self.settings, self.conn, self.traces = settings, conn, root / "traces"

        def asker() -> tuple[AgentSpec, Reader]:
            agent = build_pack(settings).agents[0]
            assert agent.reader is not None
            return agent, agent.reader

        def screens() -> tuple[str, Sequence[Screen]]:
            surface = build_pack(settings).surface
            assert surface is not None
            return "household_finance", surface.every_screen()

        surface = build_pack(settings).surface
        assert surface is not None

        self.services = Services(
            settings=settings,
            kinds={**KINDS, "own_note": OWN_NOTE},
            surface=surface,
            asker=asker,
            screens=screens,
            trace_root=self.traces,
            master_key=KEY,
            port=PORT,
            memory=memory_setup(build_pack(settings)),
            static={"/": StaticFile(b"<p>hi</p>", "text/html", ("sha256-abc",))},
        )
        self.app = create_app(self.services)

    def value(self, query: str) -> Any:
        row = self.conn.execute(query.encode()).fetchone()
        return None if row is None else row[0]

    def add_viewer(self) -> str:
        return str(
            self.value(
                "with u as (insert into app_user (display_name) values ('vic') returning id)"
                " insert into membership (household_id, user_id, role)"
                " select h.id, u.id, 'viewer' from u, household h returning id"
            )
        )

    def owner(self) -> UUID:
        return self.value("select id from membership where role = 'owner'")

    def caller(self) -> Caller:
        """The owner, at the terminal."""
        (owner,) = [m for m in list_members(self.conn) if m.id == self.owner()]
        return identify(self.conn, owner, "cli")

    def blocks(self) -> str:
        return "".join(
            path.read_text() for path in self.traces.glob("*/*.jsonl") if "web" in path.read_text()
        )


@pytest.fixture
def world(
    built_settings: DbSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[World]:
    monkeypatch.setenv("HOME", str(tmp_path))  # the importer reads the signing key from here
    with built_settings.connect(APP_ROLE, autocommit=True) as conn:
        yield World(built_settings, conn, tmp_path)


@pytest.fixture
def owner(world: World) -> Browser:
    """A browser signed in as the owner of a household with three imported rows."""
    browser = Browser(world.app)
    assert browser.post("/api/import", IMPORT).status_code == 200
    assert browser.reload()["member"]["role"] == "owner"
    return browser


def add_category(world: World, browser: Browser, name: str = "Groceries") -> str:
    reply = browser.post("/api/forms/category", {"values": {"names": name}})
    assert reply.status_code == 200, reply.text
    return reply.json()["proposal"]


# --- another website, in the same browser ---


@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        f"evil.example:{PORT}",
        "127.0.0.1",
        "localhost",
        "127.0.0.1:9999",
        f"localhost.evil.example:{PORT}",
        f"127.0.0.1:{PORT}.evil.example",
        "",
    ],
)
def test_a_rebound_host_reads_nothing(world: World, owner: Browser, host: str) -> None:
    for path in ("/", "/api/session", "/api/proposals"):
        reply = owner.http.get(path, headers={"host": host})
        assert reply.status_code == 421
        assert "csrf" not in reply.text
    reply = owner.http.post(
        "/api/queue/refresh", json={}, headers={**owner.headers(), "host": host}
    )
    assert reply.status_code == 421
    assert "Host header" in world.blocks()


def test_both_names_of_this_machine_work(owner: Browser) -> None:
    for host in ("127.0.0.1", "localhost"):
        assert owner.http.get("/", headers={"host": f"{host}:{PORT}"}).status_code == 200


@pytest.mark.parametrize(
    "origin",
    [None, "null", "https://evil.example", "http://127.0.0.1", "http://localhost:3000",
     f"https://127.0.0.1:{PORT}", f"{HERE}.evil.example"],
)  # fmt: skip
def test_a_cross_origin_write_is_refused(world: World, owner: Browser, origin: str | None) -> None:
    proposal = add_category(world, owner)
    headers = owner.headers()
    del headers["origin"], headers["sec-fetch-site"]
    if origin is not None:
        headers["origin"] = origin
    reply = owner.http.post(f"/api/proposals/{proposal}/approve", json={}, headers=headers)
    assert (reply.status_code, "Origin" in reply.json()["error"]) == (403, True)
    assert world.value("select count(*) from category") == 0
    assert "Origin header" in world.blocks()


def test_a_missing_or_wrong_csrf_token_is_refused(world: World, owner: Browser) -> None:
    proposal = add_category(world, owner)
    other = Browser(world.app)  # another session's real token
    for token in (None, "", "0" * 64, "é", other.csrf):
        headers = {k: v for k, v in owner.headers().items() if k != "x-csrf-token"}
        raw = [(k.encode(), v.encode()) for k, v in headers.items()]
        if token is not None:
            raw.append((b"x-csrf-token", token.encode()))
        reply = owner.http.post(f"/api/proposals/{proposal}/approve", json={}, headers=raw)
        assert (reply.status_code, "CSRF" in reply.json()["error"]) == (403, True)
    assert world.value("select count(*) from category") == 0
    assert "CSRF token" in world.blocks()


def test_a_write_with_no_cookie_is_refused(world: World, owner: Browser) -> None:
    owner.http.cookies.clear()
    assert owner.post("/api/queue/refresh").status_code == 403


def test_every_endpoint_that_changes_something_is_guarded(world: World, owner: Browser) -> None:
    """Walks the real routes, so a new endpoint is covered without anyone remembering to."""
    routes = [r for r in world.app.app.routes if hasattr(r, "methods")]  # type: ignore[attr-defined]
    writes = [(m, r.path) for r in routes for m in r.methods - {"GET", "HEAD"}]
    assert len(writes) >= 9
    for method, path in writes:
        reply = owner.http.request(method, path, json={}, headers={"origin": "http://evil.example"})
        assert reply.status_code == 403, path
    for route in routes:
        assert route.methods <= {"GET", "POST"}


def test_a_form_post_and_a_huge_or_unsized_body_are_refused(world: World, owner: Browser) -> None:
    url = "/api/queue/refresh"
    form = owner.http.post(url, data={"a": "b"}, headers=owner.headers())
    assert form.status_code == 415
    json_type = {**owner.headers(), "content-type": "application/json"}
    huge = owner.http.post(url, headers={**json_type, "content-length": "99999999"}, content=b"{}")
    assert huge.status_code == 413
    unsized = owner.http.post(url, headers=json_type, content=iter([b"{}"]))
    assert unsized.status_code == 411
    # The test client always sends one or the other, so ask the guard about neither.
    sent = {**owner.headers(), "content-type": "application/json", "host": f"127.0.0.1:{PORT}"}
    sent["cookie"] = f"{COOKIE}={owner.http.cookies[COOKIE]}"
    scope = {"type": "http", "method": "POST", "path": url}
    raw = [(k.encode(), v.encode()) for k, v in sent.items()]
    assert world.app.refusal({**scope, "headers": raw}) == (411, "the request has no length")
    assert world.app.refusal({**scope, "headers": [*raw, (b"content-length", b"2")]}) is None
    # Chunked wins over a length, so a small stated length would let any size through.
    both = {**json_type, "content-length": "2", "transfer-encoding": "chunked"}
    assert owner.http.post(url, headers=both, content=b"{}").status_code == 411


def test_the_page_gets_the_packs_words_from_the_pack(owner: Browser) -> None:
    wording = owner.http.get("/api/pack").json()["wording"]
    assert (wording["item"], wording["group"]) == ("transaction", "store")
    assert wording["guarded"] == "category or rule"


def test_a_repeated_header_is_refused(owner: Browser) -> None:
    headers = [*owner.headers().items(), ("origin", "http://evil.example")]
    assert owner.http.post("/api/queue/refresh", json={}, headers=headers).status_code == 400


def test_another_site_cannot_read_the_api(owner: Browser) -> None:
    for site in ("cross-site", "same-site"):  # same-site: another port on localhost
        reply = owner.http.get("/api/session", headers={"sec-fetch-site": site})
        assert reply.status_code == 403
    reply = owner.http.get("/api/session", headers={"origin": "http://evil.example"})
    assert "access-control-allow-origin" not in reply.headers


def test_every_reply_carries_the_security_headers(world: World, owner: Browser) -> None:
    replies = [
        owner.http.get("/"),
        owner.http.get("/nothing"),
        owner.http.get("/api/session"),
        owner.http.get("/", headers={"host": "evil.example"}),
        owner.post("/api/queue/refresh", {"extra": 1}),
    ]
    assert [r.status_code for r in replies] == [200, 404, 200, 421, 422]
    for reply in replies:
        policy = reply.headers["content-security-policy"]
        assert "default-src 'none'" in policy and "frame-ancestors 'none'" in policy
        assert "unsafe" not in policy and "http" not in policy and "*" not in policy
        assert reply.headers["x-frame-options"] == "DENY"
        assert reply.headers["x-content-type-options"] == "nosniff"
        assert reply.headers["cache-control"] == "no-store"
        assert reply.headers["cross-origin-resource-policy"] == "same-origin"
    assert "script-src 'self' 'sha256-abc'" in replies[0].headers["content-security-policy"]


def test_websockets_and_api_docs_are_off(world: World, owner: Browser) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert owner.http.get(path).status_code == 404
    with pytest.raises(WebSocketDisconnect) as closed, owner.http.websocket_connect("/x"):
        pass
    assert closed.value.code == 1008  # our refusal, not the router finding no such path
    assert "websocket was refused" in world.blocks()


def test_refusals_stop_being_traced_at_a_limit(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "MAX_BLOCKS_TRACED", 3)
    for _ in range(6):
        assert owner.http.get("/", headers={"host": "evil.example"}).status_code == 421
    assert world.blocks().count("Host header") == 3
    owner.http.post("/api/queue/refresh", json={}, headers={"origin": "http://evil.example"})
    assert "Origin header" in world.blocks()  # one kind of junk does not hide another


def test_the_server_binds_to_this_machine_only(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import uvicorn

    seen: dict[str, Any] = {}
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "index.html").write_text("<p>hi</p>")
    monkeypatch.setattr(command, "STATIC", tmp_path / "out")
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: seen.update(options, app=app))
    monkeypatch.setenv("REDOUBT_DATABASE", world.settings.database)
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(world.traces))
    assert main(["web", "--port", "9000"]) == 0
    assert (seen["host"], seen["proxy_headers"]) == ("127.0.0.1", False)
    assert isinstance(seen["app"], Guard)
    assert seen["app"].hosts == {"127.0.0.1:9000", "localhost:9000"}
    with pytest.raises(SystemExit):
        main(["web", "--host", "0.0.0.0"])


# --- the session cookie ---


def test_the_cookie_is_locked_down(world: World) -> None:
    header = Browser(world.app).http.get("/api/session", headers={"cookie": "x=y"})
    cookie = header.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "domain" not in cookie


def test_a_forged_or_expired_cookie_is_nobody(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = derive_key(KEY, "redoubt/cookie/v1")
    good = new_cookie(key, world.owner())
    assert read_session(key, good) is not None
    body, _, signature = good.partition(".")
    other = new_cookie(b"other", world.owner())
    for bad in (None, "", ".", body, f"{body}.", f"{body}x.{signature}", other, f"{body}.é"):
        assert read_session(key, bad) is None
    monkeypatch.setattr("redoubt.api.session.LIFETIME", -1)
    assert read_session(key, new_cookie(key, world.owner())) is None

    owner.http.cookies.clear()
    owner.http.cookies.set(COOKIE, other)
    assert owner.http.get("/api/proposals").status_code == 401
    # Even with a token that matches the forged cookie, there is no member behind it.
    owner.csrf = csrf_token(derive_key(KEY, "redoubt/csrf/v1"), other)
    assert owner.post("/api/queue/refresh").status_code == 401


def test_switching_profile_changes_the_csrf_token(world: World, owner: Browser) -> None:
    viewer, before = world.add_viewer(), owner.csrf
    owner.become(viewer)
    assert owner.csrf != before
    owner.csrf = before
    assert owner.post("/api/queue/refresh").status_code == 403


def test_several_members_must_choose(world: World, owner: Browser) -> None:
    viewer = world.add_viewer()
    fresh = Browser(world.app)
    assert fresh.reload()["member"] is None
    assert fresh.http.get("/api/proposals").status_code == 401
    assert fresh.post("/api/session", {"member": str(uuid4())}).status_code == 404
    fresh.become(viewer)
    assert fresh.reload()["member"]["name"] == "vic"


def test_other_cookies_on_localhost_do_no_harm(world: World, owner: Browser) -> None:
    """Every port on localhost shares one cookie jar."""
    ours = owner.http.cookies[COOKIE]
    owner.http.cookies.clear()
    for junk in ('prefs={"theme":"dark"}', "flag", "x=a b", "a[b]=1", "n=\u00e9", f"{COOKIE}=junk"):
        for cookie in (f"{junk}; {COOKIE}={ours}", f"{COOKIE}={ours}; {junk}"):
            raw = [(b"cookie", cookie.encode("latin-1"))]
            assert owner.http.get("/api/proposals", headers=raw).status_code == 200, junk
            raw += [(k.encode(), v.encode()) for k, v in owner.headers().items()]
            assert owner.http.post("/api/queue/refresh", json={}, headers=raw).status_code == 200
    assert read_cookies("a=1; my_redoubt_session=x") == []


# --- who may do what ---


def test_a_viewer_can_look_but_change_nothing(world: World, owner: Browser) -> None:
    proposal = add_category(world, owner)
    owner.become(world.add_viewer())
    assert len(owner.http.get("/api/proposals").json()["proposals"]) == 1
    txn = str(world.value("select id from txn limit 1"))
    item = {"id": txn, "current": None, "choice": "Groceries"}
    for path, body in (
        (f"/api/proposals/{proposal}/approve", {}),
        (f"/api/proposals/{proposal}/reject", {}),
        ("/api/queue/refresh", {}),
        ("/api/queue/guess", {"asked": []}),
        ("/api/queue/decide", {"items": [item]}),
        ("/api/queue/correct", {"items": [item]}),
        ("/api/queue/decide-next", {"items": [item], "values": {}}),
        ("/api/queue/reject", {"ids": [txn]}),
        ("/api/forms/category", {"values": {"names": "X"}}),
        ("/api/import", IMPORT),
    ):
        reply = owner.post(path, body)
        assert reply.status_code in (400, 403) and "only an owner" in reply.json()["error"], path
    assert world.value("select count(*) from category") == 0
    assert world.value("select count(*) from import_batch") == 1
    assert world.value("select status from proposal") == "pending"
    for refusal in ("import a file", "look for suggestions", "reject suggestions"):
        assert f"only an owner may {refusal}" in world.blocks()


def test_reading_needs_a_chosen_member(world: World, owner: Browser) -> None:
    world.add_viewer()
    nobody = Browser(world.app)
    for path in ("/api/pack", "/api/queue", "/api/proposals", "/api/runs", f"/api/runs/{uuid4()}"):
        assert nobody.http.get(path).status_code == 401, path
    assert "choose who you are" in world.blocks()


def test_a_switch_an_import_and_a_rejection_are_traced(world: World, owner: Browser) -> None:
    def traces() -> str:
        return "".join(path.read_text() for path in world.traces.glob("*/*.jsonl"))

    assert "imported 3 of 3 rows from file" in traces()
    assert owner.post("/api/import", {**IMPORT, "data": base64.b64encode(b"SECRET").decode()})
    assert "refused" in traces() and "SECRET" not in traces()
    viewer = world.add_viewer()
    owner.become(viewer)
    assert f"this browser is now {viewer} (viewer)" in traces()
    owner.become(str(world.owner()))
    owner.post("/api/queue/reject", {"ids": [str(uuid4())]})
    assert f"{world.owner()} rejected category suggestions: none" in traces()


def test_a_busy_household_does_not_hide_a_members_runs(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = owner.post("/api/ask", {"question": "total for 2026?"}).json()["run_id"]
    for n in range(5):
        add_category(world, owner, f"C{n}")
    monkeypatch.setattr("redoubt.api.runs.LISTED", 1)
    assert [r["id"] for r in questions(owner)] == [run]


def test_the_list_of_runs_says_what_was_corrected(world: World, owner: Browser) -> None:
    """Asking a corrected question again without its corrections gives another answer."""
    owner.post("/api/import", IMPORT)
    asked = {"question": "total for 2026?"}
    owner.post("/api/ask", asked)
    owner.post("/api/ask", {**asked, "corrections": {"months": "2026-09"}})
    assert [run["corrections"] for run in questions(owner)] == [{"months": "2026-09"}, {}]


def section_types(browser: Browser, id: str) -> list[tuple[str, list[str]]]:
    reply = browser.http.get(f"/api/runs/{id}")
    assert reply.status_code == 200, reply.text
    return [(s["title"], [e["type"] for e in s["events"]]) for s in reply.json()["sections"]]


def test_a_change_shows_who_asked_for_it_and_then_each_decision(
    world: World, owner: Browser
) -> None:
    proposal = add_category(world, owner)
    add_category(world, owner, "Another")  # its trace must not be the one that is found
    assert section_types(owner, proposal) == [("Change proposed", ["proposal"])]
    owner.become(world.add_viewer())
    assert owner.post(f"/api/proposals/{proposal}/approve").status_code == 403
    owner.become(str(world.owner()))
    owner.post(f"/api/proposals/{proposal}/approve")
    steps = section_types(owner, proposal)
    assert [title for title, _ in steps] == ["Change proposed", *["Decision on a proposal"] * 2]
    assert [types for _, types in steps] == [["proposal"], ["blocked"], ["approval"]]
    first = owner.http.get(f"/api/runs/{proposal}").json()["sections"][0]["events"][0]
    assert first["proposal_id"] == proposal and first["payload"] == {"names": ["Groceries"]}


def test_a_change_whose_first_step_is_gone_says_so(world: World, owner: Browser) -> None:
    proposal = add_category(world, owner)
    (path,) = [p for p in world.traces.glob("*/*.jsonl") if proposal in p.read_text()]
    path.unlink()
    assert section_types(owner, proposal) == [("Change proposed", [])]  # the page says "can't read"


def test_a_change_made_in_someone_elses_run_does_not_show_that_run(
    world: World, owner: Browser
) -> None:
    """Not possible yet: no run may propose. When one can, its question is still its member's."""
    proposal = add_category(world, owner)
    (path,) = [p for p in world.traces.glob("*/*.jsonl") if proposal in p.read_text()]
    (event,) = read_trace(path)
    assert isinstance(event, ProposalEvent)
    path.unlink()
    fields = event.model_dump(include={"proposal_id", "kind", "payload", "reason"})
    write_run(world, UUID(world.add_viewer()), (ProposalEvent, fields), END)
    assert section_types(owner, proposal) == [("Change proposed", [])]


def test_a_private_change_can_be_opened_only_by_its_member(world: World, owner: Browser) -> None:
    viewer = UUID(world.add_viewer())
    path = trace_path(world.traces, uuid4(), datetime.now(UTC).date())
    with TraceWriter(path, uuid4()) as trace:
        note = create_proposal(
            world.conn,
            world.services.kinds,
            trace,
            kind="own_note",
            payload={"text": "x"},
            reason="r",
            proposed_by=viewer,
            source="test",
        )
    assert owner.http.get(f"/api/runs/{note}").status_code == 404
    owner.become(str(viewer))
    assert section_types(owner, str(note)) == [("Change proposed", ["proposal"])]


def test_an_import_can_be_opened_by_whoever_made_it(world: World, owner: Browser) -> None:
    second = world.value(
        "with u as (insert into app_user (display_name) values ('bo') returning id)"
        " insert into membership (household_id, user_id, role)"
        " select h.id, u.id, 'owner' from u, household h returning id"
    )
    owner.become(str(second))
    assert owner.post("/api/import", IMPORT).status_code == 200
    bad = {**IMPORT, "data": base64.b64encode(b"SECRET").decode()}
    assert owner.post("/api/import", bad).status_code == 400
    refused, done, first = owner.http.get("/api/runs").json()["runs"]
    assert (done["kind"], done["surface"], done["stop_reason"]) == ("job", "web", "imported")
    assert refused["stop_reason"] == "refused"
    # The household's first import was made before anyone existed, so any owner may open it.
    assert first["stop_reason"] == "imported"
    assert section_types(owner, done["id"]) == [("Run", ["run_start", "notice", "run_end"])]
    assert section_types(owner, refused["id"]) == [("Run", ["run_start", "blocked", "run_end"])]
    assert "SECRET" not in owner.http.get(f"/api/runs/{refused['id']}").text
    (block,) = promises(owner)["blocks"]["items"]
    assert block["run_id"] == refused["id"]

    for other in (str(world.owner()), world.add_viewer()):
        owner.become(other)
        assert owner.http.get(f"/api/runs/{done['id']}").status_code == 404
        listed = {run["id"] for run in owner.http.get("/api/runs").json()["runs"]}
        assert listed.isdisjoint({done["id"], refused["id"]})
    assert owner.http.get(f"/api/runs/{first['id']}").status_code == 404  # the viewer, still


def test_a_screen_from_any_pack_is_served_and_is_this_members_own(
    world: World, owner: Browser
) -> None:
    services = replace(world.services, screens=lambda: ("garden_pack", [GardenScreen()]))
    browser = Browser(create_app(services))
    shown = browser.http.get("/api/screens/garden").json()
    assert shown["view"]["headline"] == "Two beds are dry"
    assert [q["id"] for q in shown["questions"]] == ["water", "plants"]
    assert browser.http.get("/api/screens/kitchen").status_code == 404
    # It is no question that anyone asked, so it is in neither list. Its steps can still be opened.
    assert questions(browser) == []
    assert shown["run_id"] not in {r["id"] for r in browser.http.get("/api/runs").json()["runs"]}
    assert promises(browser)["runs"]["total"] == 0
    ((title, types),) = section_types(browser, shown["run_id"])
    assert title == "Run" and types.count("reading") == 2
    browser.become(world.add_viewer())
    assert browser.http.get(f"/api/runs/{shown['run_id']}").status_code == 404
    assert browser.http.get("/api/screens/garden").status_code == 200


def test_a_choice_on_a_screen_opens_its_own_figures_and_rows(world: World, owner: Browser) -> None:
    screen = PickingScreen()
    services = replace(world.services, screens=lambda: ("garden_pack", [screen]))
    http = Browser(create_app(services)).http
    (choice,) = http.get("/api/screens/garden").json()["view"]["blocks"]
    assert choice["type"] == "choice"
    assert [option["pick"] for option in choice["options"]] == ["north", "south"]
    screen.ran.clear()
    shown = http.get("/api/screens/garden?pick=south").json()
    assert shown["view"]["headline"] == "The garden: South has 7 more"
    rows = http.get("/api/screens/garden/bean?pick=south").json()
    assert rows["error"] is None and rows["table"]["rows"]
    ran = list(screen.ran)
    # Neither is a question of the screen around it, or a choice it offers. Nothing is run for them.
    assert http.get("/api/screens/garden/bean").status_code == 404
    for path in ("/api/screens/garden", "/api/screens/garden/bean"):
        for pick in ("", "west", "south' OR '1'='1"):
            assert http.get(path, params={"pick": pick}).status_code == 404
    assert screen.ran == ran


def test_a_letter_opens_like_a_screen_and_so_does_what_it_names(
    world: World, owner: Browser
) -> None:
    services = replace(world.services, screens=lambda: ("garden_pack", [GardenLetter()]))
    http = Browser(create_app(services)).http
    (said,) = http.get("/api/screens/garden_letter").json()["view"]["blocks"]
    (bed,) = [piece["pick"] for piece in said["said"] if isinstance(piece, dict) and piece["pick"]]
    closer = http.get(f"/api/screens/garden_letter?pick={bed}").json()
    assert closer["view"]["headline"].startswith("The garden: North")


def test_typed_words_fill_in_the_sentence_over_the_web(owner: Browser) -> None:
    assert owner.http.get("/api/pack").json()["asking"] == "asking"
    typed = owner.post("/api/screens/asking/typed", {"text": "What was my income in November?"})
    assert typed.status_code == 200 and typed.json()["pick"].startswith("came_in.")
    found = owner.http.get("/api/screens/asking", params={"pick": typed.json()["pick"]}).json()
    assert found["error"] is None and found["view"]["headline"].startswith("Income")
    assert owner.http.get("/api/screens/asking?pick=a.b.c.d").status_code == 404
    assert owner.post("/api/screens/letter/typed", {"text": "hello"}).status_code == 404
    assert owner.post("/api/screens/asking/typed", {"text": "x" * 501}).status_code == 422


def test_the_page_learns_of_the_letter_and_what_is_enclosed(owner: Browser) -> None:
    pack = owner.http.get("/api/pack").json()
    assert pack["letter"] == {"name": "letter", "enclosed": ["year", "regular"]}
    assert "letter" not in [screen["name"] for screen in pack["screens"]]
    assert owner.http.get("/api/screens/letter").json()["error"] is None


def test_a_screen_with_no_choice_refuses_one(owner: Browser) -> None:
    assert owner.http.get("/api/screens/home?pick=2026-11").status_code == 404


def test_home_shows_the_household_and_the_rows_behind_a_number(owner: Browser) -> None:
    assert owner.http.get("/api/pack").json()["screens"] == [
        {"name": "home", "title": "Home"},
        {"name": "year", "title": "Year"},
        {"name": "regular", "title": "Regular payments"},
    ]
    shown = owner.http.get("/api/screens/home").json()
    assert shown["error"] is None and shown["view"]["headline"]
    behind = owner.http.get("/api/screens/home/by_month").json()
    assert behind["error"] is None and behind["table"]["columns"][-1] == "amount"
    assert owner.http.get("/api/screens/home/nope").status_code == 404


def test_a_decision_on_the_costliest_store_changes_home(world: World, owner: Browser) -> None:
    owner.post("/api/import", {**IMPORT, "data": base64.b64encode(SPELLINGS).decode()})
    owner.post(f"/api/proposals/{add_category(world, owner, 'Groceries')}/approve")
    world.conn.execute("update txn set posted_on = %s", (date.today(),))
    queue = owner.http.get("/api/queue").json()
    stakes: dict[str, int] = {}
    for name, cents in world.conn.execute("select id::text, abs(amount_cents) from txn").fetchall():
        group = next(i["group"] for i in queue["items"] if i["id"] == name)
        stakes[group] = stakes.get(group, 0) + cents
    assert [g["group"] for g in queue["first"]] == sorted(stakes, key=lambda g: (-stakes[g], g))

    def rows() -> dict[str, dict[str, Any]]:
        shown = owner.http.get("/api/screens/home").json()
        (listing,) = [b for b in shown["view"]["blocks"] if b["type"] == "listing"]
        return {row["label"]: row for row in listing["rows"]}

    def categories() -> dict[str, float]:
        return {name: row["size"] for name, row in rows().items()}

    before = categories()
    assert list(before) == ["No category yet"]
    chosen = [i for i in queue["items"] if i["group"] == queue["first"][0]["group"]]
    items = [{"id": i["id"], "current": None, "choice": "Groceries"} for i in chosen]
    count = "select count(*) from write_log"
    (writes,) = world.conn.execute(count).fetchone() or (0,)
    assert owner.post("/api/queue/correct", {"items": items}).json()["changes"] == len(items)
    after = categories()
    assert set(after) == {"Groceries", "No category yet"}
    assert round(sum(after.values()), 2) == round(sum(before.values()), 2)
    assert (world.conn.execute(count).fetchone() or (0,))[0] > writes
    # Something is still open, so what is filed is only the low end. Filing the last closes it.
    assert rows()["Groceries"]["high"] > rows()["Groceries"]["size"]
    left = owner.http.get("/api/queue").json()["items"]
    items = [{"id": i["id"], "current": None, "choice": "Groceries"} for i in left]
    assert owner.post("/api/queue/decide", {"items": items}).json()["changes"] == len(items)
    assert rows()["Groceries"]["high"] is None


def test_the_agent_screen_lists_a_rule_and_removing_it_waits_for_approval(
    world: World, owner: Browser
) -> None:
    owner.post(f"/api/proposals/{add_category(world, owner)}/approve")
    rule = {"pattern": "fresh", "match": "contains", "category": "Groceries", "priority": "100"}
    made = owner.post("/api/forms/rule", {"values": rule}).json()["proposal"]
    owner.post(f"/api/proposals/{made}/approve")
    (taught,) = owner.http.get("/api/agent").json()["taught"]
    asked = owner.post(f"/api/forms/{taught['form']}", {"values": taught["values"]}).json()
    assert len(owner.http.get("/api/agent").json()["taught"]) == 1  # only proposed

    viewer = world.add_viewer()
    owner.become(viewer)
    assert owner.http.get("/api/agent").status_code == 200
    assert owner.post(f"/api/proposals/{asked['proposal']}/approve").json()["status"] != "done"
    owner.become(str(world.owner()))
    assert owner.post(f"/api/proposals/{asked['proposal']}/approve").json()["status"] == "done"
    assert owner.http.get("/api/agent").json()["taught"] == []


def test_each_member_sees_what_changed_since_their_own_last_visit(
    world: World, owner: Browser
) -> None:
    def news(browser: Browser) -> list[tuple[str, str]] | None:
        found = browser.post("/api/visit").json()
        if found["since"] is None:
            assert found["items"] == []
            return None
        return [(item["label"], item["detail"]) for item in found["items"]]

    def time_passes(minutes: int) -> None:
        """For the bookmarks and for what was done, so that their order stays as it is."""
        by = f"interval '{minutes} minutes'"
        for change in (
            f"update visit set seen_at = seen_at - {by}, started_at = started_at - {by},"
            f" since = since - {by}",
            f"update import_batch set imported_at = imported_at - {by}",
        ):
            world.conn.execute(change.encode())
        # The app may not change its own log, so this takes the owner of the tables.
        with world.settings.connect(OWNER_ROLE) as conn:
            conn.execute(f"update write_log set applied_at = applied_at - {by}".encode())

    def file(category: str, count: int) -> None:
        items = [
            {"id": i["id"], "current": None, "choice": category}
            for i in owner.http.get("/api/queue").json()["items"][:count]
        ]
        assert owner.post("/api/queue/decide", {"items": items}).json()["changes"] == count

    vic = Browser(world.app)
    vic.become(world.add_viewer())
    assert news(owner) is None and news(vic) is None  # a first visit
    assert news(owner) is None and news(vic) is None  # and still the first
    owner.post(f"/api/proposals/{add_category(world, owner)}/approve")
    file("Groceries", 2)

    time_passes(40)
    said = "2 transactions were given a category"
    assert news(vic) == news(vic) == [(said, "Groceries 2. By owner")]  # a reload keeps it
    assert news(owner) == [(said, "Groceries 2. By you")]
    file("Groceries", 1)
    assert news(owner) == [(said, "Groceries 2. By you")]  # the third is from this visit
    time_passes(10)
    assert news(vic) == [("3 transactions were given a category", "Groceries 3. By owner")]

    newer = base64.b64encode(FILE.replace(b"40.00", b"41.00")).decode()
    values = {"account": "Visa", "kind": "(already exists)", "profile": "card_debit_credit"}
    assert owner.post("/api/import", {"data": newer, "values": values}).status_code == 200
    time_passes(40)
    assert news(vic) == [("1 transaction was imported to Visa", "By owner")]
    time_passes(40)
    assert news(vic) == []

    nobody = Browser(world.app)
    assert nobody.post("/api/visit").status_code == 401


def test_a_screen_needs_a_profile(world: World, owner: Browser) -> None:
    world.add_viewer()  # so that there is someone to choose between
    nobody = Browser(world.app)
    for path in ("/api/screens/home", "/api/screens/home/by_month", "/api/agent"):
        assert nobody.http.get(path).status_code == 401


def test_a_correction_names_the_run_it_corrects(world: World, owner: Browser) -> None:
    asked = {"question": "How much did I spend in 2026?"}
    first = owner.post("/api/ask", asked).json()["run_id"]
    fixes = {"corrections": {"kind": "count"}, "corrects": first}
    second = owner.post("/api/ask", {**asked, **fixes}).json()["run_id"]
    refused = {"corrections": {"nope": "1"}, "corrects": second}
    third = owner.post("/api/ask", {**asked, **refused}).json()["run_id"]
    links = {run["id"]: run["corrects"] for run in questions(owner)}
    assert links == {first: None, second: first, third: second}


def test_a_correction_cannot_name_a_run_that_is_not_yours(world: World, owner: Browser) -> None:
    """And it can't be used to find out whether a run exists."""
    asked = {"question": "How much did I spend in 2026?"}
    mine = owner.post("/api/ask", asked).json()["run_id"]
    proposal = add_category(world, owner)  # has a trace, but is no run
    owner.become(world.add_viewer())
    me = owner.http.get("/api/session").json()["member"]["id"]
    job = write_run(world, UUID(me), END, kind="job").stem  # theirs, but it is no question
    replies = [
        owner.post("/api/ask", {**asked, "corrects": id})
        for id in (mine, str(uuid4()), proposal, job)
    ]
    assert {reply.status_code for reply in replies} == {404}
    assert len({reply.text for reply in replies}) == 1
    assert questions(owner) == []  # nothing was asked


def test_an_import_that_fails_in_an_unexpected_way_ends_with_a_record(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> None:
        raise ValueError("SECRET row")

    monkeypatch.setattr("household_finance.importer._import_data", broken)
    assert owner.post("/api/import", IMPORT).status_code == 500
    run = owner.http.get("/api/runs").json()["runs"][0]
    assert (run["kind"], run["stop_reason"]) == ("job", "error")
    ((_, types),) = section_types(owner, run["id"])
    assert types == ["run_start", "error", "run_end"]
    assert "SECRET" not in owner.http.get(f"/api/runs/{run['id']}").text


def test_a_proposing_step_from_just_before_midnight_is_found(world: World, owner: Browser) -> None:
    """The file is opened before the proposal is stored, so its folder can be the day before."""
    proposal = add_category(world, owner)
    (path,) = [p for p in world.traces.glob("*/*.jsonl") if proposal in p.read_text()]
    before = date.fromisoformat(path.parent.name) - timedelta(days=1)
    (world.traces / before.isoformat()).mkdir()
    path.rename(world.traces / before.isoformat() / path.name)
    assert section_types(owner, proposal) == [("Change proposed", ["proposal"])]


def test_jobs_do_not_push_questions_out_of_the_list(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("redoubt.api.runs.LISTED", 2)
    question = write_run(world, world.owner(), END).stem
    for _ in range(3):
        write_run(world, world.owner(), END, kind="job")
    listed = owner.http.get("/api/runs").json()["runs"]
    assert [run["kind"] for run in listed].count("job") == 2
    assert question in {run["id"] for run in listed}


def test_a_job_counts_for_the_cloud_promise_only_if_it_used_a_model(
    world: World, owner: Browser
) -> None:
    owner.post("/api/queue/refresh", {})
    assert promises(owner)["runs"] == {"total": 0, "by_route": {}}
    cloud = (RouteEvent, dict(route="api", provider="p", reason="r"))
    write_run(world, world.owner(), cloud, END, kind="job")
    write_run(world, world.owner(), kind="job")  # never ended, so nobody knows
    assert promises(owner)["runs"]["by_route"] == {"api": 1, "unknown": 1}


def test_a_demoted_owner_is_a_viewer_at_once(world: World, owner: Browser) -> None:
    proposal = add_category(world, owner)
    world.conn.execute("update membership set role = 'viewer'")
    assert owner.post(f"/api/proposals/{proposal}/approve").status_code == 403


def test_runs_are_filtered_by_member(world: World, owner: Browser) -> None:
    viewer = world.add_viewer()
    mine = owner.post("/api/ask", {"question": "What did I spend in total in 2026?"}).json()
    agent, reader = world.services.asker()
    _, cli_path = run_reading(
        "from the cli", agent, reader, [], world.traces, caller=world.caller()
    )
    cli_run = cli_path.stem
    old = write_run(world, WEEK1_MEMBERSHIP, END).stem  # from before the terminal said who asked
    listed = {run["id"] for run in owner.http.get("/api/runs").json()["runs"]}
    assert {mine["run_id"], cli_run, old} <= listed
    assert owner.http.get(f"/api/runs/{mine['run_id']}").status_code == 200

    owner.become(viewer)
    assert owner.http.get("/api/runs").json()["runs"] == []
    for run in (mine["run_id"], cli_run, old, str(uuid4())):
        reply = owner.http.get(f"/api/runs/{run}")
        assert (reply.status_code, reply.json()) == (404, {"error": "no such run"})
    theirs = owner.post("/api/ask", {"question": "total for 2026?"}).json()["run_id"]
    assert [r["id"] for r in owner.http.get("/api/runs").json()["runs"]] == [theirs]


def test_a_private_proposals_trace_is_hidden(world: World, owner: Browser) -> None:
    viewer = world.add_viewer()
    trace_id = uuid4()
    path = trace_path(world.traces, trace_id, datetime.now(UTC).date())
    with TraceWriter(path, trace_id) as trace:
        proposal = create_proposal(
            world.conn,
            world.services.kinds,
            trace,
            kind="own_note",
            payload={"text": "x"},
            reason="r",
            proposed_by=UUID(viewer),
            source="test",
        )
    assert owner.post(f"/api/proposals/{proposal}/approve").json()["error"] == "no such proposal"
    assert owner.http.get("/api/proposals").json()["proposals"] == []
    assert owner.http.get(f"/api/runs/{proposal}").status_code == 404
    # Even from a run of the owner's own that names it.
    run_id = uuid4()
    with TraceWriter(trace_path(world.traces, run_id, datetime.now(UTC).date()), run_id) as run:
        start = {"session_id": uuid4(), "membership_id": world.owner(), "role": "owner"}
        about = {"surface": "web", "agent": "a", "pack": "p", "user_input": "q"}
        run.emit(RunStart, **start, **about, harness_version="0", eval_mode=False)
        run.emit(ProposalEvent, proposal_id=proposal, kind="own_note", payload={}, reason="r")
    owner.become(viewer)
    assert owner.post(f"/api/proposals/{proposal}/reject").status_code == 200
    assert owner.http.get(f"/api/runs/{proposal}").json()["sections"]
    owner.become(str(world.owner()))
    assert len(owner.http.get(f"/api/runs/{run_id}").json()["sections"]) == 1


# --- the flows the screens use ---


def test_a_correction_that_worked_never_reads_as_undone(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner.post(f"/api/proposals/{add_category(world, owner)}/approve")
    ids = [i["id"] for i in owner.http.get("/api/queue").json()["items"]]

    def full_disk(*args: Any) -> UUID:  # room for the category's traces, but not the rule's
        if args[3] == "add_rule":
            raise TraceError(28, "No space left on device")
        return propose(*args)

    with monkeypatch.context() as patched:
        patched.setattr("household_finance.categorize.propose", full_disk)
        reply = owner.post(
            "/api/queue/correct",
            {"items": [{"id": ids[0], "current": None, "choice": "Groceries"}]},
        )
    assert reply.status_code == 200 and "no rule was proposed" in reply.json()["message"]
    assert world.value("select count(*) from txn where category_id is not null") == 1

    # Upper-casing this undoes its normalizing, which once made the rule invalid.
    world.conn.execute(
        "update txn set norm_description = %s", ("\u03c4\u03b1\u0390\u03b6\u03c9 shop",)
    )
    items = [{"id": i, "current": None, "choice": "Groceries"} for i in ids[1:]]
    reply = owner.post("/api/queue/correct", {"items": items})
    assert reply.json()["proposal"]
    owner.post(f"/api/proposals/{reply.json()['proposal']}/approve")
    world.conn.execute("update txn set category_id = null, category_source = null")
    assert owner.post("/api/queue/refresh").json()["message"].startswith("3 suggested")


def test_the_page_can_ask_the_local_model(world: World, owner: Browser) -> None:
    assert owner.post("/api/queue/guess", {"asked": []}).status_code == 409  # there is none here
    provider = FakeProvider(answer("1: Groceries\n2: Groceries"))
    local = OneThread(provider)
    services = replace(world.services, local=local, pack=lambda: build_pack(world.settings))
    asking = Browser(create_app(services))
    asking.become(str(world.owner()))
    refused = asking.post("/api/queue/guess", {"asked": []})
    assert refused.status_code == 400 and "no categories" in refused.json()["error"]
    owner.post(f"/api/proposals/{add_category(world, owner)}/approve")

    before = world.value("select count(*) from write_log")
    found = asking.post("/api/queue/guess", {"asked": []}).json()
    assert found["suggested"] >= 1 and found["left"] == 0 and found["failed"] is None
    assert world.value("select count(*) from category_suggestion where source = 'model'") >= 1
    assert world.value("select count(*) from write_log") == before  # a guess changes nothing
    again = asking.post("/api/queue/guess", {"asked": found["asked"]}).json()
    assert again["asked"] == [] and len(provider.requests) == 1


def test_one_thread_does_all_of_the_models_work() -> None:
    seen: list[int] = []

    class Watched(FakeProvider):
        def chat(self, request: ChatRequest) -> ChatResponse:
            seen.append(threading.get_ident())
            return super().chat(request)

    provider = OneThread(Watched(answer("a"), answer("b"), answer("c"), ProviderError("full")))
    request = ChatRequest(messages=[UserMessage(content="hi")], tools=[])
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert len(list(pool.map(provider.chat, [request] * 3))) == 3
    with pytest.raises(ProviderError, match="full"):
        provider.chat(request)
    assert len(set(seen)) == 1 and seen[0] != threading.get_ident()


def test_rejecting_one_rule_leaves_the_next_one(world: World, owner: Browser) -> None:
    owner.post(f"/api/proposals/{add_category(world, owner, 'Odd, Groceries')}/approve")
    for category, pattern, priority in (("Odd", "fresh", "9"), ("Groceries", "fresh mart", "50")):
        rule = {"pattern": pattern, "match": "contains", "category": category}
        made = owner.post("/api/forms/rule", {"values": {**rule, "priority": priority}}).json()
        owner.post(f"/api/proposals/{made['proposal']}/approve")
    owner.post("/api/queue/refresh")
    for expected in ("Odd", "Groceries", None):
        items = owner.http.get("/api/queue").json()["items"]
        assert {i["suggested"] for i in items if i["label"].startswith("FRESH")} == {expected}
        owner.post("/api/queue/reject", {"ids": [i["id"] for i in items]})
        owner.post("/api/queue/refresh")
    assert "rejected_before (2 transactions)" in "".join(
        path.read_text() for path in world.traces.glob("*/*.jsonl")
    )


SPELLINGS = b"""\
2026-12-01\tBRIGHT BASKET #504\t40.00\t\t4500********0000
2026-12-02\tSQ *BRIGHT BASKET\t2.50\t\t4500********0000
2026-12-03\tBRIGHTBASKET*133441\t7.25\t\t4500********0000
2026-12-04\tBRIGHT BASKET #504 REFUND\t\t5.00\t4500********0000
2026-12-05\tBRIGHT BASKET GAS\t30.00\t\t4500********0000
"""


def test_the_queue_names_each_rows_store_and_a_decision_changes_only_its_rows(
    world: World, owner: Browser
) -> None:
    owner.post("/api/import", {**IMPORT, "data": base64.b64encode(SPELLINGS).decode()})
    owner.post(f"/api/proposals/{add_category(world, owner, 'Groceries, Odd')}/approve")
    queue = owner.http.get("/api/queue").json()
    group = [i for i in queue["items"] if i["group"] == "BRIGHT BASKET"]
    # Every row keeps its own text, so that a wrong group can be seen.
    assert {i["label"] for i in group} == {
        "BRIGHT BASKET #504",
        "SQ *BRIGHT BASKET",
        "BRIGHTBASKET*133441",
        "BRIGHT BASKET #504 REFUND",
    }
    assert {i["group"] for i in queue["items"] if i not in group} == {
        "BRIGHT BASKET GAS",
        "FRESH MART TORONTO",
        "<IMG SRC=X ![X](HTTPS://EVIL.EXAMPLE/)",
    }

    # What the page sends for this group with one row unticked, worked out by the page's own code.
    (shown,) = [g for g in page(queue["items"], [], "Groceries") if g["name"] == "BRIGHT BASKET"]
    assert {i["id"] for i in shown["send"]["items"]} == {i["id"] for i in group}
    off = next(i["id"] for i in group if i["label"].startswith("BRIGHTBASKET"))
    (shown,) = [g for g in page(queue["items"], [off], "Groceries") if g["name"] == "BRIGHT BASKET"]
    assert shown["send"]["path"] == "/api/queue/correct"
    reply = owner.post(shown["send"]["path"], {"items": shown["send"]["items"]})
    assert reply.json()["changes"] == 3 and reply.json()["proposal"]
    changed = world.conn.execute("select id::text from txn where category_id is not null")
    assert {row[0] for row in changed.fetchall()} == {i["id"] for i in group} - {off}
    # A row that was seen and left out is not given the same category by an exact rule.
    items = [i for i in queue["items"] if i["label"].startswith("FRESH")]
    world.conn.execute(
        "update txn set norm_description = 'FRESH MART' where norm_description like 'FRESH%'"
    )
    body = {"id": items[0]["id"], "current": None, "choice": "Groceries"}
    assert owner.post("/api/queue/correct", {"items": [body]}).json()["proposal"] is None
    # The one left is still in the same group, though the rest of its store is done.
    left = [i for i in owner.http.get("/api/queue").json()["items"] if i["id"] == off]
    assert [i["group"] for i in left] == ["BRIGHT BASKET"]


def test_a_store_and_its_rule_are_one_approval(world: World, owner: Browser) -> None:
    owner.post(f"/api/proposals/{add_category(world, owner, 'Groceries, Odd')}/approve")
    queue = owner.http.get("/api/queue").json()
    fresh = [i for i in queue["items"] if i["label"].startswith("FRESH")]
    items = [{"id": i["id"], "current": None, "choice": "Groceries"} for i in fresh]
    log, rules = "select count(*) from write_log", "select count(*) from rule"
    before = world.value(log)

    shown = owner.post("/api/queue/next", {"items": items}).json()["next"]
    lines = dict(shown["lines"])
    assert lines["Rule"] == "A description that starts with FRESH MART: Groceries"
    assert lines["Of these rows"] == "it matches 2 of 2"
    assert lines["Matches today"] == "2 transactions, 2 without a category"
    assert world.value(log) == before and world.value("select count(*) from proposal") == 1

    # Another rule than the one shown is refused, and then nothing at all is done.
    other = {**shown["values"], "pattern": "FRESH"}
    reply = owner.post("/api/queue/decide-next", {"items": items, "values": other})
    assert reply.status_code == 400 and "changed since" in reply.json()["error"]
    assert world.value(log) == before and world.value(rules) == 0

    body = {"items": items, "values": shown["values"]}
    reply = owner.post("/api/queue/decide-next", body).json()
    assert reply["status"] == "done" and reply["changes"] == 3
    assert world.value("select count(*) from txn where category_id is not null") == 2
    assert world.value(rules) == 1
    kinds = world.conn.execute(
        "select kind, status from proposal order by created_at desc limit 1"
    ).fetchall()
    assert kinds == [("set_category_and_add_rule", "applied")]  # and no second one waits
    # Now there is nothing more to add for these.
    seen = [{**i, "current": "Groceries"} for i in items]
    assert owner.post("/api/queue/next", {"items": seen}).json()["next"] is None


def test_a_correction_is_one_choice_about_rows_that_are_the_same_now(
    world: World, owner: Browser
) -> None:
    owner.post(f"/api/proposals/{add_category(world, owner, 'Groceries, Odd')}/approve")
    one, two = [i["id"] for i in owner.http.get("/api/queue").json()["items"]][:2]
    first = {"id": one, "current": None, "choice": "Groceries"}
    for second in (
        {"id": two, "current": None, "choice": "Odd"},
        {"id": two, "current": "Odd", "choice": "Groceries"},
        first,  # the same row twice
    ):
        reply = owner.post("/api/queue/correct", {"items": [first, second]})
        assert reply.status_code == 400, reply.text
    assert world.value("select count(*) from txn where category_id is not null") == 0


def test_a_decision_carries_what_the_page_showed(world: World, owner: Browser) -> None:
    owner.post(f"/api/proposals/{add_category(world, owner, 'Odd, Groceries')}/approve")
    txn = owner.http.get("/api/queue").json()["items"][0]["id"]
    owner.post("/api/queue/decide", {"items": [{"id": txn, "current": None, "choice": "Odd"}]})
    seen = {"id": txn, "current": "Odd", "choice": "Groceries"}
    assert owner.post("/api/queue/decide", {"items": [seen]}).status_code == 200


def test_a_paired_transfer_gets_no_category(world: World, owner: Browser) -> None:
    owner.post(f"/api/proposals/{add_category(world, owner)}/approve")
    txn = str(world.value("select id from txn limit 1"))
    world.conn.execute("update txn set transfer_pair_id = %s where id = %s", (uuid4(), txn))
    item = {"id": txn, "current": None, "choice": "Groceries"}
    reply = owner.post("/api/queue/decide", {"items": [item]})
    assert reply.status_code == 409 and "transfer" in reply.json()["error"]


def test_only_one_first_import_can_have_nobody_behind_it(world: World) -> None:
    importer = world.services.surface.importer
    assert importer is not None
    values: dict[str, str] = IMPORT["values"]  # type: ignore[assignment]
    importer.run(world.conn, None, world.traces, FILE, values)
    with pytest.raises(SurfaceError, match="just created the household"):
        importer.run(world.conn, None, world.traces, FILE, values)
    assert world.value("select count(*) from import_batch") == 1


def test_accounts_that_look_alike_or_never_end_are_refused(world: World, owner: Browser) -> None:
    for name in ("Vi\u200bsa", "x" * 101, "a\nb"):
        values = {**IMPORT["values"], "account": name}  # type: ignore[dict-item]
        reply = owner.post("/api/import", {**IMPORT, "values": values})
        assert (reply.status_code, "visible characters" in reply.json()["error"]) == (400, True)
    for name in ("a\0b", "a\ud800b"):
        values = {**IMPORT["values"], "account": name}  # type: ignore[dict-item]
        body = json.dumps({**IMPORT, "values": values}).encode()
        headers = {**owner.headers(), "content-type": "application/json"}
        assert owner.http.post("/api/import", content=body, headers=headers).status_code == 422
    assert world.value("select count(*) from account") == 1


def test_a_file_over_the_limit_is_refused(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("household_finance.importer.MAX_FILE_BYTES", 10)
    reply = owner.post("/api/import", IMPORT)
    assert reply.status_code == 400 and "the limit is 10" in reply.json()["error"]


def test_import_categorize_approve_ask_and_inspect(world: World, owner: Browser) -> None:
    proposal = add_category(world, owner, "Groceries, Odd")
    (shown,) = owner.http.get("/api/proposals").json()["proposals"]
    assert (shown["id"], shown["payload"]) == (proposal, {"names": ["Groceries", "Odd"]})
    assert owner.post(f"/api/proposals/{proposal}/approve").json()["changes"] == 2

    rule = {"pattern": "fresh mart", "match": "contains", "category": "Groceries", "priority": "9"}
    made = owner.post("/api/forms/rule", {"values": rule}).json()["proposal"]
    owner.post(f"/api/proposals/{made}/approve")
    message = owner.post("/api/queue/refresh").json()["message"]
    assert message == "2 suggested by rules, 1 still need a choice"

    queue = owner.http.get("/api/queue").json()
    assert queue["choices"] == ["Groceries", "Odd"]
    assert [i["suggested"] for i in queue["items"]] == ["Groceries", "Groceries", None]
    hostile = queue["items"][2]
    assert hostile["label"].startswith("<img src=x")  # sent as it is, for the page to show as text

    first, second = queue["items"][:2]
    assert owner.post("/api/queue/reject", {"ids": [second["id"]]}).json() == {"rejected": 1}
    assert (
        owner.post("/api/queue/refresh").json()["message"].startswith("1 suggested")
    )  # stays gone
    item = {"id": first["id"], "current": None, "choice": "Groceries"}
    assert owner.post("/api/queue/decide", {"items": [item]}).json()["changes"] == 1
    again = owner.post("/api/queue/decide", {"items": [item]})  # the page is out of date now
    assert again.status_code == 409 and "another category since" in again.json()["error"]
    fixed = {"id": hostile["id"], "current": None, "choice": "Odd"}
    corrected = owner.post("/api/queue/correct", {"items": [fixed]}).json()
    assert corrected["changes"] == 1 and corrected["proposal"]
    stale = owner.post("/api/queue/correct", {"items": [{**fixed, "choice": "Groceries"}]})
    assert stale.status_code == 409  # current is "Odd" now, not what this page showed

    answer = owner.post(
        "/api/ask",
        {"question": "How much did I spend on Groceries in December 2026?"},
    ).json()
    assert answer["table"]["rows"] == [["40.00"]]
    assert "ask.transactions" in answer["sql"]
    assert {f["name"] for f in answer["fields"]} >= {"kind", "categories", "months"}
    count = owner.post(
        "/api/ask",
        {
            "question": "How much did I spend on Groceries in December 2026?",
            "corrections": {"kind": "count"},
        },
    ).json()
    assert count["table"]["rows"] == [["1"]]
    assert next(f for f in count["fields"] if f["name"] == "kind")["source"] == "correction"
    bad = owner.post("/api/ask", {"question": "x", "corrections": {"nope": "1"}}).json()
    assert "no field" in bad["error"] and bad["sql"] is None

    (section,) = owner.http.get(f"/api/runs/{answer['run_id']}").json()["sections"]
    assert section["events"][0]["type"] == "run_start"
    assert section["events"][0]["surface"] == "web"
    (proposing, decision) = owner.http.get(f"/api/runs/{proposal}").json()["sections"]
    assert [e["type"] for e in proposing["events"]] == ["proposal"]
    assert decision["events"][0]["applied"] is True


def test_the_first_import_needs_nobody_and_the_next_needs_a_choice(world: World) -> None:
    browser = Browser(world.app)
    assert browser.http.get("/api/pack").status_code == 200  # the import form, before anyone exists
    bad = browser.post("/api/import", {**IMPORT, "data": "%%%"})
    assert bad.status_code == 400
    assert browser.post("/api/import", IMPORT).status_code == 200
    assert browser.post("/api/import", IMPORT).status_code == 401  # there is an owner now


def test_an_import_is_recorded_against_the_member_who_made_it(world: World, owner: Browser) -> None:
    second = world.value(
        "with u as (insert into app_user (display_name) values ('bo') returning id)"
        " insert into membership (household_id, user_id, role)"
        " select h.id, u.id, 'owner' from u, household h returning id"
    )
    owner.become(str(second))
    assert owner.post("/api/import", IMPORT).status_code == 200
    newest = "select imported_by from import_batch order by imported_at desc limit 1"
    assert world.value(newest) == second


def test_errors_say_little(world: World, owner: Browser) -> None:
    reply = owner.post("/api/ask", {"question": "SECRET", "x": "SECRET"})
    assert reply.status_code == 422 and "SECRET" not in reply.text
    bad = {"values": {**IMPORT["values"], "profile": "nope"}, "data": ""}  # type: ignore[dict-item]
    assert owner.post("/api/import", bad).status_code == 400
    assert owner.post("/api/queue/reject", {"ids": ["x"]}).status_code == 400
    assert owner.post("/api/forms/nope", {"values": {}}).status_code == 404
    assert owner.post("/api/forms/rule", {"values": {"priority": "x"}}).status_code == 400

    down = replace(world.services, settings=replace(world.settings, port=1))
    client = TestClient(create_app(down), base_url=HERE)
    reply = client.get("/api/session")
    assert reply.status_code == 503 and "docker compose" in reply.text


def test_an_unexpected_failure_is_still_json_and_says_nothing(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise ValueError("SECRET")

    monkeypatch.setattr(app_module, "list_pending", broken)
    reply = owner.http.get("/api/proposals")
    assert reply.status_code == 500 and "terminal" in reply.json()["error"]
    assert "SECRET" not in reply.text and "content-security-policy" in reply.headers


def test_every_reply_loses_control_characters(world: World, owner: Browser) -> None:
    dirty = "fresh\x1b[2J\u202e mart 2026"
    asked = owner.post("/api/ask", {"question": dirty}).json()
    answer = owner.post("/api/ask", {"question": "x", "corrections": {dirty: "1"}})
    listed = owner.http.get("/api/runs")
    shown = owner.http.get(f"/api/runs/{asked['run_id']}")
    owner.post("/api/forms/category", {"values": {"names": "Odd"}})
    world.conn.execute("update app_user set display_name = %s", ("a\x1b[2J\u202eb",))
    pending = owner.http.get("/api/proposals")
    assert pending.json()["proposals"][0]["proposed_by"] == "ab"
    for reply in (answer, listed, shown, pending):
        assert "\\u001b" not in reply.text and "\u202e" not in reply.text
        assert "\x1b" not in reply.text


def test_text_loses_its_control_characters(world: World, owner: Browser) -> None:
    world.conn.execute("update txn set norm_description = %s", ("a\x1b[2Jb\u202ec",))
    items = owner.http.get("/api/queue").json()["items"]
    assert {i["label"] for i in items} == {"abc"}
    assert not any("\x1b" in i["group"] or "\u202e" in i["group"] for i in items)


# --- the built page ---


def test_static_files_come_from_a_fixed_table(tmp_path: Path) -> None:
    out = tmp_path / "out"
    (out / "_next").mkdir(parents=True)
    (out / "index.html").write_text("<script>a()</script><script src=/x.js></script>")
    (out / "_next" / "x.js").write_text("1")
    (tmp_path / "secret").write_text("s")
    (out / "link").symlink_to(tmp_path / "secret")
    files = load_static(out)
    assert set(files) == {"/", "/index.html", "/_next/x.js"}
    assert files["/"].script_hashes == script_hashes("<script>a()</script>")
    assert len(files["/"].script_hashes) == 1


def test_paths_cannot_leave_the_table(owner: Browser) -> None:
    for path in ("/../secret", "/%2e%2e/secret", "/..%2fsecret", "//etc/passwd", "/.env"):
        assert owner.http.get(path).status_code == 404


def test_a_script_hash_matches_the_browsers() -> None:
    # The example in the CSP specification.
    assert script_hashes("<script>alert('Hello, world.');</script>") == (
        "sha256-qznLcsROx4GACP2dm0UCKCzCG+HiZ1guq6ZZDob/Tng=",
    )
    assert script_hashes("<script>a && b < c</script>") != script_hashes("<script>a</script>")


def test_a_run_records_who_asked(world: World, owner: Browser) -> None:
    def start() -> RunStart:
        run = owner.post("/api/ask", {"question": "total for 2026?"}).json()["run_id"]
        (path,) = world.traces.glob(f"*/{run}.jsonl")
        event = read_trace(path)[0]
        assert isinstance(event, RunStart)
        return event

    first, second = start(), start()
    assert (first.membership_id, first.role, first.surface) == (world.owner(), "owner", "web")
    assert first.session_id == second.session_id == world.value("select id from session")


def test_asking_on_a_database_that_was_not_updated(world: World, owner: Browser) -> None:
    with world.settings.connect(OWNER_ROLE, autocommit=True) as conn:
        conn.execute("alter table session drop column last_used_at")
    reply = owner.post("/api/ask", {"question": "total for 2026?"})
    assert reply.status_code == 503 and "redoubt db setup" in reply.json()["error"]


def test_a_category_is_left_out_of_totals_from_the_browser(world: World, owner: Browser) -> None:
    for name in ("Savings", "Income"):
        owner.post(f"/api/proposals/{add_category(world, owner, name)}/approve")

    def form() -> dict[str, Any]:
        forms = owner.http.get("/api/pack").json()["forms"]
        return next(f for f in forms if f["name"] == "totals")

    category = form()["fields"][0]
    assert category["options"] == ["Savings"]  # Income is never part of spending
    assert category["sections"] == []  # one name needs no headings
    values = {"category": "Savings", "totals": "Leave it out"}
    assert owner.post("/api/forms/totals", {"values": {**values, "totals": "x"}}).status_code == 400
    made = owner.post("/api/forms/totals", {"values": values})
    assert made.status_code == 200, made.text
    assert world.value("select in_totals from category where name = 'Savings'") is True
    assert owner.post(f"/api/proposals/{made.json()['proposal']}/approve").status_code == 200
    assert world.value("select in_totals from category where name = 'Savings'") is False
    assert "Left out now: Savings." in form()["fields"][0]["help"]


# --- the facts behind the three promises ---


def promises(browser: Browser) -> dict[str, Any]:
    reply = browser.http.get("/api/promises")
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_the_page_accepts_the_servers_real_answer(world: World, owner: Browser) -> None:
    """The page refuses any answer it doesn't know the form of, so the two must agree."""
    proposal = add_category(world, owner)
    assert owner.post(f"/api/proposals/{proposal}/approve").status_code == 200
    add_category(world, owner, "Pets")
    owner.post("/api/ask", {"question": "q", "corrections": {"nope": "1"}})
    facts = promises(owner)
    verdicts = judge({**facts, "member": "me"})  # "me" is who the helper asks for
    assert [verdicts[name]["state"] for name in ("approval", "cloud", "blocked")] == [
        "waiting",
        "fine",
        "blocked",
    ]
    assert facts["member"] == str(world.owner())


def questions(browser: Browser) -> list[dict[str, Any]]:
    """The runs that are questions. The import that set the household up is a run too."""
    return [r for r in browser.http.get("/api/runs").json()["runs"] if r["kind"] == "question"]


def details(browser: Browser) -> list[str]:
    return [item["detail"] for item in promises(browser)["blocks"]["items"]]


def write_run(
    world: World,
    member: UUID,
    *events: tuple[type[Any], dict[str, Any]],
    kind: str = "question",
) -> Path:
    """A run's trace, written by the real writer."""
    run_id = uuid4()
    path = trace_path(world.traces, run_id, datetime.now(UTC).date())
    with TraceWriter(path, run_id) as trace:
        who = {"session_id": uuid4(), "membership_id": member, "role": "owner"}
        about = {"surface": "web", "agent": "a", "pack": "p", "user_input": "q", "kind": kind}
        trace.emit(RunStart, **who, **about, harness_version="0", eval_mode=False)
        for event_type, fields in events:
            trace.emit(event_type, **fields)
    return path


END = (
    RunEnd,
    dict(stop_reason="answered", answer=None, steps=0, tool_calls=0)
    | dict(tokens_in=0, tokens_out=0, latency_ms=0),
)
MODEL = (
    ModelCall,
    dict(step=1, provider="x", tokens_in=1, tokens_out=1, latency_ms=1, temperature=0, seed=None),
)


def test_the_promises_need_a_chosen_member(world: World, owner: Browser) -> None:
    world.add_viewer()
    assert Browser(world.app).http.get("/api/promises").status_code == 401


def test_the_promises_count_what_happened(world: World, owner: Browser) -> None:
    owner.post(f"/api/proposals/{add_category(world, owner)}/approve")
    owner.post(f"/api/proposals/{add_category(world, owner, 'Fun')}/reject")
    add_category(world, owner, "Rent")
    run = owner.post("/api/ask", {"question": "total for 2026?"}).json()["run_id"]
    bad = {"question": "total?", "corrections": {"nonsense": "x"}}
    refused = owner.post("/api/ask", bad).json()["run_id"]
    facts = promises(owner)
    assert facts["not_checked"] == 0
    assert facts["changes"]["imports"] == 1
    assert facts["changes"]["waiting"] == 1 and facts["changes"]["decided_total"] == 2
    newest, oldest = facts["changes"]["decided"]
    assert (newest["decision"], newest["changes"]) == ("rejected", 0)
    assert (oldest["decision"], oldest["changes"]) == ("approved", 1)
    assert oldest["decided_by"] == owner.reload()["member"]["name"]
    assert facts["runs"] == {"total": 2, "by_route": {"rules": 2}}
    (block,) = facts["blocks"]["items"]
    assert (block["what"], block["run_id"]) == ("correction", refused) and run != refused
    assert facts["blocks"]["total"] == 1 and facts["blocks"]["more"] is False


def test_a_cloud_run_is_never_counted_as_anything_else(world: World, owner: Browser) -> None:
    def route(name: str) -> tuple[type[Any], dict[str, Any]]:
        return RouteEvent, {"route": name, "provider": "p", "reason": "r"}

    me = world.owner()
    write_run(world, me, route("rules"), route("api"), route("local"), END)
    write_run(world, me, route("rules"), route("local"), END)
    write_run(world, me, MODEL, END)  # a model answered, and nothing says which
    write_run(world, me)  # cut off before it said
    write_run(world, me, END)  # ended without needing one
    write_run(world, me, route("rules"), MODEL, END)  # rules don't call a model
    write_run(world, me, route("local"))  # the end is lost, and may have named the cloud
    facts = promises(owner)
    by_route = {"api": 1, "local": 1, "unknown": 4, "none": 1}
    assert facts["runs"] == {"total": 7, "by_route": by_route}
    assert facts["not_checked"] == 2


def test_another_members_unfinished_run_says_nothing(world: World, owner: Browser) -> None:
    write_run(world, UUID(world.add_viewer()))
    assert promises(owner)["not_checked"] == 0


def test_a_change_approved_meanwhile_is_not_lost(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal = add_category(world, owner)

    def slow(*args: Any) -> Any:
        found = list_decided(*args)
        assert owner.post(f"/api/proposals/{proposal}/approve").status_code == 200
        return found

    monkeypatch.setattr("redoubt.api.promises.list_decided", slow)
    changes = promises(owner)["changes"]
    assert (changes["waiting"], changes["decided_total"]) == (1, 0)  # as it was at the start
    monkeypatch.undo()
    changes = promises(owner)["changes"]
    assert (changes["waiting"], changes["decided_total"]) == (0, 1)


def test_a_trace_that_cannot_be_trusted_is_counted(world: World, owner: Browser) -> None:
    def checked_by(change: Any) -> int:
        path = write_run(world, world.owner(), (Blocked, dict(what="limit", detail="d")), END)
        assert promises(owner)["not_checked"] == 0
        change(path)
        missed = promises(owner)["not_checked"]
        path.unlink(missing_ok=True)
        return missed

    def drop_line(path: Path) -> None:
        lines = path.read_bytes().splitlines(keepends=True)
        path.write_bytes(lines[0] + lines[2])

    assert checked_by(lambda path: path.write_bytes(path.read_bytes()[:-20])) == 1
    assert checked_by(lambda path: path.write_bytes(b"")) == 1
    assert checked_by(lambda path: path.write_bytes(b"\xff\xfe")) == 1
    assert checked_by(drop_line) == 1
    assert checked_by(lambda path: path.chmod(0)) == 1


def test_a_trace_folder_that_cannot_be_opened_is_counted(world: World, owner: Browser) -> None:
    day = next(world.traces.iterdir())
    for folder in (day, world.traces):
        folder.chmod(0)
        try:
            assert promises(owner)["not_checked"] == 1
        finally:
            folder.chmod(0o700)
    assert promises(owner)["not_checked"] == 0
    world.traces.rename(world.traces.with_name("gone"))
    assert promises(owner)["not_checked"] == 1


def test_a_deleted_log_is_admitted_and_started_again(world: World, owner: Browser) -> None:
    for _ in range(2):
        owner.http.get("/", headers={"host": "evil.example"})
        for path in world.traces.glob("*/*.jsonl"):
            path.unlink()
    owner.http.get("/", headers={"host": "evil.example"})
    facts = promises(owner)["blocks"]
    assert facts["total"] == 1 and facts["more"] is True


def test_an_attempt_with_no_room_for_its_trace_is_admitted(world: World, owner: Browser) -> None:
    proposal = add_category(world, owner)
    day = next(world.traces.iterdir())
    day.chmod(0o500)
    try:
        assert owner.post(f"/api/proposals/{proposal}/approve").status_code == 500
        assert promises(owner)["blocks"]["more"] is True
    finally:
        day.chmod(0o700)


def test_today_starts_at_local_midnight(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    try:
        start = start_of_today()
        assert (start.hour, start.minute) == (0, 0)
        assert start.utcoffset() == timedelta(hours=5, minutes=30)
    finally:
        monkeypatch.undo()
        time.tzset()


def test_the_promises_lose_control_characters(world: World, owner: Browser) -> None:
    write_run(world, world.owner(), (Blocked, dict(what="limit", detail="a\x1b[31mb")), END)
    assert "\x1b" not in details(owner)[0]


def test_more_traces_than_are_read_is_not_a_clean_result(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    for _ in range(3):
        write_run(world, world.owner(), END)
    monkeypatch.setattr("redoubt.api.promises.MAX_FILES", 1)
    assert promises(owner)["not_checked"] >= 3


def test_an_unowned_block_from_an_older_version_is_counted(world: World, owner: Browser) -> None:
    path = approval_trace_path(world.traces, uuid4(), datetime.now(UTC).date())
    with TraceWriter(path, uuid4()) as trace:
        trace.emit(Blocked, what="proposal", detail="secret of nobody known")
    facts = promises(owner)
    assert facts["not_checked"] == 1 and facts["blocks"]["total"] == 0


def test_only_today_counts_even_in_an_old_file(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner.http.get("/", headers={"host": "evil.example"})
    log = next(p for p in world.traces.glob("*/*.jsonl") if "Host header" in p.read_text())
    old = world.traces / "2020-01-01"  # a server started long ago keeps writing here
    old.mkdir()
    log.rename(old / log.name)
    assert details(owner) == ["the Host header is not this server"]
    owner.post(f"/api/proposals/{add_category(world, owner)}/approve")
    owner.post("/api/ask", {"question": "total for 2026?"})
    facts = promises(owner)
    assert facts["runs"]["total"] == 1 and facts["changes"]["decided_total"] == 1
    tomorrow = datetime.now(UTC) + timedelta(days=1)
    monkeypatch.setattr("redoubt.api.app.start_of_today", lambda: tomorrow)
    later = tomorrow.timestamp() + 60
    for path in world.traces.glob("*/*.jsonl"):
        os.utime(path, (later, later))  # written to later, but these lines are from before
    monkeypatch.setattr(app_module, "MAX_BLOCKS_TRACED", 1)
    owner.http.get("/", headers={"host": "evil.example"})  # over the limit, but before then
    facts = promises(owner)
    assert facts["blocks"] == {"items": [], "total": 0, "more": False}
    assert facts["runs"]["total"] == 0
    assert facts["changes"]["decided_total"] == 0 and facts["changes"]["imports"] == 0


def test_refusals_that_were_not_recorded_are_admitted(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "MAX_BLOCKS_TRACED", 2)
    for _ in range(2):
        owner.http.get("/", headers={"host": "evil.example"})
    assert promises(owner)["blocks"]["more"] is True  # the log's last line says it stops
    owner.http.get("/", headers={"host": "evil.example"})
    for path in world.traces.glob("*/*.jsonl"):
        path.unlink()  # as if the limit was reached on an earlier day
    facts = promises(owner)
    assert facts["blocks"] == {"items": [], "total": 0, "more": True}


def test_a_refusal_the_trace_could_not_hold_is_admitted(world: World) -> None:
    world.traces.write_text("a file where the folder should be")
    browser = Browser(world.app)
    browser.http.get("/", headers={"host": "evil.example"})
    world.traces.unlink()
    assert browser.post("/api/import", IMPORT).status_code == 200
    browser.reload()
    assert promises(browser)["blocks"]["more"] is True


def test_a_viewer_sees_their_own_refusals_and_so_does_the_household(
    world: World, owner: Browser
) -> None:
    proposal = add_category(world, owner)
    owner.become(world.add_viewer())
    owner.post(f"/api/proposals/{proposal}/approve")
    owner.post("/api/forms/category", {"values": {"names": "X"}})
    owner.post("/api/import", IMPORT)
    mine = promises(owner)["blocks"]["items"]
    assert len(mine) == 3
    assert [item["by"] for item in mine] == [None, "vic", "vic"]
    owner.become(str(world.owner()))
    assert promises(owner)["blocks"]["items"] == mine


def test_the_promises_keep_members_apart(world: World, owner: Browser) -> None:
    """Neither the runs, nor that a private proposal exists, nor that someone tried it."""
    viewer = UUID(world.add_viewer())
    path = trace_path(world.traces, uuid4(), datetime.now(UTC).date())
    with TraceWriter(path, uuid4()) as trace:
        private = create_proposal(
            world.conn,
            world.services.kinds,
            trace,
            kind="own_note",
            payload={"text": "x"},
            reason="r",
            proposed_by=viewer,
            source="test",
        )
    refused_path = trace_path(world.traces, uuid4(), datetime.now(UTC).date())
    with TraceWriter(refused_path, uuid4()) as trace, pytest.raises(ProposalError):
        create_proposal(
            world.conn,
            world.services.kinds,
            trace,
            kind="own_note",
            payload={"wrong": "x"},
            reason="r",
            proposed_by=viewer,
            source="test",
        )
    unknown_path = trace_path(world.traces, uuid4(), datetime.now(UTC).date())
    with TraceWriter(unknown_path, uuid4()) as trace, pytest.raises(ProposalError):
        create_proposal(  # a kind from a removed pack may well have been private
            world.conn,
            {},
            trace,
            kind="own_note",
            payload={"text": "x"},
            reason="r",
            proposed_by=viewer,
            source="test",
        )
    limit = (Blocked, dict(what="limit", detail="the viewer's own run"))
    write_run(world, viewer, limit, END)
    before = promises(owner)
    assert before["changes"]["waiting"] == 0 and before["runs"]["total"] == 0
    assert before["blocks"]["total"] == 0 and before["not_checked"] == 0

    # Refused for an id that exists and for one that does not: nothing may tell them apart.
    seen: list[dict[str, Any]] = []
    for target in (private, uuid4()):
        owner.post(f"/api/proposals/{target}/approve")
        newest = promises(owner)["blocks"]["items"][0]
        seen.append({key: value for key, value in newest.items() if key != "at"})
    assert seen[0] == seen[1] and str(private) not in json.dumps(seen)

    owner.become(str(viewer))
    # Their own run and their own refused notes, but not that the owner tried.
    assert details(owner) == ["the viewer's own run", PRIVATE_DETAIL, PRIVATE_DETAIL]
    assert owner.post(f"/api/proposals/{private}/reject").status_code == 200
    assert owner.post(f"/api/proposals/{private}/reject").json()["status"] == "already"
    assert promises(owner)["blocks"]["total"] == 3  # a second click is not a refusal
    assert promises(owner)["changes"]["decided_total"] == 1
    owner.become(str(world.owner()))
    assert promises(owner)["changes"]["decided_total"] == 0
    assert promises(owner)["blocks"]["total"] == 2  # only the owner's own two tries


PRIVATE_SQL = "select * from public.txn"


def test_sql_the_database_refuses_is_shown_as_blocked(world: World, owner: Browser) -> None:
    """A model's SQL, through the real tool, query isolation and read role."""

    def ask(sql: str) -> dict[str, Any]:
        pack = build_pack(world.settings)
        script = FakeProvider(calls(("ask_spending", json.dumps({"sql": sql}))), answer())
        run_question(
            "q",
            pack.agents[0],
            pack,
            script,
            world.traces,
            conn=world.conn,
            caller=world.caller(),
            master_key=KEY,
        )
        return promises(owner)["blocks"]

    assert ask("selct amount")["total"] == 0  # a typo is only a typo
    blocks = ask(PRIVATE_SQL)
    assert blocks["total"] == 1 and blocks["items"][0]["what"] == "query"
    assert blocks["items"][0]["detail"] == "ask_spending: permission denied for schema public"
    assert blocks["items"][0]["run_id"] is not None
    assert ask("delete from ask.transactions")["total"] == 2


def test_refused_sql_from_a_reading_is_shown_as_blocked(world: World, owner: Browser) -> None:
    agent, reader = world.services.asker()

    class Bad:
        fields, run = reader.fields, reader.run

        def read(self, question: str, corrections: Mapping[str, str]) -> Reading:
            return Reading((ReadingField("kind", "total", "question"),), PRIVATE_SQL)

    run_reading("q", agent, Bad(), [], world.traces, caller=world.caller())
    (block,) = promises(owner)["blocks"]["items"]
    assert (block["what"], block["detail"]) == (
        "query",
        "reading_sql: permission denied for schema public",
    )


def test_a_change_that_cannot_be_applied_is_shown_as_blocked(world: World, owner: Browser) -> None:
    first, second = add_category(world, owner), add_category(world, owner)
    assert owner.post(f"/api/proposals/{first}/approve").status_code == 200
    assert owner.post(f"/api/proposals/{second}/approve").status_code == 409
    (block,) = promises(owner)["blocks"]["items"]
    assert "there is already a category named" in block["detail"]
    assert block["by"] == owner.reload()["member"]["name"]


def test_a_refused_import_is_shown_as_blocked(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bad = {**IMPORT, "data": base64.b64encode(b"SECRET").decode()}
    assert owner.post("/api/import", bad).status_code == 400
    # The same from the terminal, which does not say who ran it, and a file that is too big.
    monkeypatch.setattr("redoubt.db.command.load_settings", lambda: world.settings)
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(world.traces))
    monkeypatch.setattr("household_finance.importer.MAX_FILE_BYTES", 10)
    (tmp_path / "big.csv").write_bytes(b"SECRET" * 10)
    argv = ["import", str(tmp_path / "big.csv"), "--account", "Visa"]
    assert main([*argv, "--profile", "card_debit_credit"]) == 1
    facts = promises(owner)
    assert facts["not_checked"] == 0
    assert [item["what"] for item in facts["blocks"]["items"]] == ["import", "import"]
    assert [item["by"] is None for item in facts["blocks"]["items"]] == [True, False]
    assert "SECRET" not in json.dumps(facts)
    assert facts["blocks"]["items"][0]["detail"] == "import refused, a file over the size limit"


def without_database(world: World, owner: Browser) -> Browser:
    """The same browser and session, on a server whose database is not there."""
    down = create_app(replace(world.services, settings=replace(world.settings, port=1)))
    owner.http = TestClient(
        down, base_url=HERE, raise_server_exceptions=False, cookies=owner.http.cookies
    )
    return owner


def errors(world: World) -> list[ErrorEvent]:
    events = [e for path in world.traces.glob("*/*.jsonl") for e in read_trace(path)]
    return [e for e in events if isinstance(e, ErrorEvent)]


def test_the_promises_are_unknown_without_the_database(world: World, owner: Browser) -> None:
    assert without_database(world, owner).http.get("/api/promises").status_code == 503


def test_a_question_with_the_database_down_leaves_a_trace(world: World, owner: Browser) -> None:
    down = without_database(world, owner)
    reply = down.post("/api/ask", {"question": "SECRET question"})
    assert reply.status_code == 503 and "could not connect" in reply.json()["error"]
    down.post(f"/api/proposals/{uuid4()}/approve")
    ask, approve = errors(world)
    assert (ask.where, ask.message) == ("POST /api/ask", "could not connect to the database")
    assert approve.where == "POST /api/proposals/{proposal_id}/{action}"  # no id
    assert "SECRET" not in "".join(p.read_text() for p in world.traces.glob("*/*.jsonl"))


def test_database_errors_stop_being_traced_until_the_next_day(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "MAX_ERRORS_TRACED", 2)
    down = without_database(world, owner)
    for _ in range(4):
        assert down.http.get("/api/runs").status_code == 503
    assert [e.message.endswith("recorded today)") for e in errors(world)] == [False, True]
    down.post("/api/ask", {"question": "q"})
    assert len(errors(world)) == 3  # one endpoint does not hide another

    class Tomorrow(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return datetime.now(tz) + timedelta(days=1)

    monkeypatch.setattr(app_module, "datetime", Tomorrow)
    down.http.get("/api/runs")
    assert len(errors(world)) == 4


def test_a_query_the_database_gives_up_on_is_traced(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deadlock(*_: object) -> None:
        raise psycopg.errors.DeadlockDetected("SECRET row")

    monkeypatch.setattr(app_module, "list_pending", deadlock)
    reply = owner.http.get("/api/proposals")
    assert reply.status_code == 503 and "Try again" in reply.json()["error"]
    (error,) = errors(world)
    assert (error.where, error.message) == (
        "GET /api/proposals",
        "the database could not finish: 40P01",
    )


def test_an_outage_with_nowhere_to_trace_still_gets_its_message(
    world: World, owner: Browser
) -> None:
    down = without_database(world, owner)
    world.traces.rename(world.traces.with_name("gone"))
    world.traces.write_text("a file where the folder should be")
    reply = down.http.get("/api/runs")
    assert reply.status_code == 503 and "could not connect" in reply.json()["error"]


def test_a_database_lost_during_a_commit_is_not_called_undone(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The import is saved, then the connection goes before the answer comes back."""
    real = import_rows

    def cut_after(conn: psycopg.Connection[TupleRow], *args: Any, **kwargs: Any) -> Any:
        real(conn, *args, **kwargs)
        kill = "select pg_terminate_backend(%s)"
        with world.settings.connect(SUPERUSER, autocommit=True) as other:
            other.execute(kill, (conn.info.backend_pid,))
        conn.execute("select pg_sleep(5)")  # so the kill always lands first

    monkeypatch.setattr("household_finance.importer.import_rows", cut_after)
    more = FILE + b"2026-12-09\tNEW SHOP\t1.00\t\t4500********0000\n"
    values = {**IMPORT["values"], "kind": "credit"}
    body = {"data": base64.b64encode(more).decode(), "values": values}
    reply = owner.post("/api/import", body)
    assert world.value("select count(*) from import_batch") == 2
    assert reply.status_code == 503
    assert "may or may not have been saved" in reply.json()["error"]
    found = errors(world)  # one in the import's own trace, one in the server's log
    assert len(found) == 2
    assert all("may or may not have been saved" in error.message for error in found)


# --- the database lost partway, inside work that has a trace of its own ---

SAVING = "the database connection was lost, so this may or may not have been saved"
DRIVER_WORDS = ("terminating connection", "server closed", "connection is closed", "Admin")


def cut(world: World, conn: psycopg.Connection[TupleRow]) -> None:
    """End this connection from outside. The harness's own roles aren't allowed to."""
    with world.settings.connect(SUPERUSER, autocommit=True) as other:
        # The number is how many ms to wait until it is really gone.
        done = other.execute("select pg_terminate_backend(%s, 5000)", (conn.info.backend_pid,))
        assert done.fetchone() == (True,)


def cut_before(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    real: Callable[..., Any],
    call: int = 1,
) -> None:
    """Cut the connection just before the given call of `real`, whose first argument it is."""
    seen = 0

    def wrapped(conn: psycopg.Connection[TupleRow], *args: Any, **kwargs: Any) -> Any:
        nonlocal seen
        seen += 1
        if seen == call:
            cut(world, conn)
        return real(conn, *args, **kwargs)

    monkeypatch.setattr(target, wrapped)


def own_errors(world: World) -> list[ErrorEvent]:
    """The errors in the traces of the work itself, not in the server's own log."""
    return [e for e in errors(world) if not e.where.startswith(("GET ", "POST "))]


def assert_no_driver_words(world: World, reply: str) -> None:
    traces = "".join(path.read_text() for path in world.traces.glob("*/*.jsonl"))
    assert [w for w in DRIVER_WORDS if w in reply or w in traces] == []


@pytest.mark.parametrize("lost_at", [1, 2, 3, 4])
def test_a_question_lost_while_the_names_are_read_says_so(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch, lost_at: int
) -> None:
    seen = 0

    def counted(conn: psycopg.Connection[TupleRow], *args: Any) -> QueryResult:
        nonlocal seen
        seen += 1
        if seen == lost_at:
            cut(world, conn)
        return _fetch_capped(conn, *args)

    monkeypatch.setattr("redoubt.query_isolation._fetch_capped", counted)
    reply = owner.post("/api/ask", {"question": "How much did I spend at NOSUCH in 2026?"}).json()
    assert seen == lost_at  # the rest are not tried
    assert "the database connection was lost" in reply["error"]
    assert reply["missing"] == [] and reply["fields"] == [] and reply["sql"] is None
    (error,) = own_errors(world)
    assert (error.where, error.message) == ("reading", reply["error"])
    (run,) = questions(owner)
    assert run["stop_reason"] == "error"
    assert promises(owner)["not_checked"] == 0
    assert_no_driver_words(world, json.dumps(reply))


@pytest.mark.parametrize(
    ("target", "real", "path", "body", "where"),
    [
        ("household_finance.importer.import_rows", import_rows, "import", None, "import"),
        (
            "household_finance.categorize._suggest",
            _suggest,
            "queue/refresh",
            {},
            "look for category suggestions",
        ),
        (
            "household_finance.screens.reject_suggestions",
            reject_suggestions,
            "queue/reject",
            {"ids": [str(UUID(int=1))]},
            "reject suggestions",
        ),
        (
            "household_finance.categorize.create_proposal",
            create_proposal,
            "queue/decide",
            {"items": [{"id": str(UUID(int=1)), "current": None, "choice": "Groceries"}]},
            "propose a change",
        ),
        (
            "redoubt.api.app.create_proposal",
            create_proposal,
            "forms/category",
            {"values": {"names": "Groceries"}},
            "propose a change",
        ),
    ],
)
def test_work_lost_partway_ends_its_own_trace(
    world: World,
    owner: Browser,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    real: Callable[..., Any],
    path: str,
    body: dict[str, Any] | None,
    where: str,
) -> None:
    cut_before(world, monkeypatch, target, real)
    reply = owner.post(f"/api/{path}", IMPORT if body is None else body)
    assert reply.status_code == 503 and SAVING in reply.json()["error"]
    (error,) = own_errors(world)
    assert (error.where, error.message) == (where, SAVING)
    facts = promises(owner)
    assert facts["not_checked"] == 0
    assert facts["runs"]["by_route"].get("unknown", 0) == 0
    assert_no_driver_words(world, reply.text)


def test_a_job_lost_partway_is_listed_as_ended_in_an_error(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut_before(world, monkeypatch, "household_finance.categorize._suggest", _suggest)
    owner.post("/api/queue/refresh", {})
    ends = [
        event
        for path in world.traces.glob("*/*.jsonl")
        for event in read_trace(path)
        if event.type == "run_end"
    ]
    assert [(end.stop_reason, end.error) for end in ends if end.error] == [("error", SAVING)]


@pytest.mark.parametrize("lost_at", ["looking for a rule", "proposing the rule"])
def test_a_correction_lost_after_the_category_is_saved(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch, lost_at: str
) -> None:
    proposal = add_category(world, owner)
    assert owner.post(f"/api/proposals/{proposal}/approve").status_code == 200
    txn = world.value("select id from txn where category_id is null order by id limit 1")
    if lost_at == "proposing the rule":
        name = "household_finance.categorize.create_proposal"
        cut_before(world, monkeypatch, name, create_proposal, call=2)
    else:

        def then_cut(conn: psycopg.Connection[TupleRow], *args: Any) -> Outcome:
            outcome = approve(conn, *args)
            cut(world, conn)
            return outcome

        monkeypatch.setattr("household_finance.categorize.approve", then_cut)
    body = {"id": str(txn), "current": None, "choice": "Groceries"}
    reply = owner.post("/api/queue/correct", {"items": [body]})
    assert reply.status_code == 200
    assert reply.json()["message"] == (
        "applied, but it is not known whether a rule was proposed: the database connection was lost"
    )
    assert world.value(f"select category_id is not null from txn where id = '{txn}'")
    (error,) = own_errors(world)
    assert error.message.startswith("the database connection was lost")
    assert promises(owner)["not_checked"] == 0
    assert_no_driver_words(world, reply.text)


def cut_at_commit(world: World, monkeypatch: pytest.MonkeyPatch, number: int = 1) -> None:
    """Cut the connection as the given transaction, counted from now, is about to commit."""
    real = psycopg.Transaction.__exit__
    seen = 0

    def wrapped(self: psycopg.Transaction, *error: Any) -> Any:
        nonlocal seen
        seen += 1
        if seen == number:
            cut(world, self.connection)
        return real(self, *error)

    monkeypatch.setattr(psycopg.Transaction, "__exit__", wrapped)


def test_a_job_lost_at_its_commit_does_not_say_it_succeeded(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut_at_commit(world, monkeypatch)
    reply = owner.post("/api/queue/refresh", {})
    assert reply.status_code == 503 and SAVING in reply.json()["error"]
    (error,) = own_errors(world)
    assert (error.where, error.message) == ("look for category suggestions", SAVING)
    (run,) = [r for r in owner.http.get("/api/runs").json()["runs"] if "suggest" in r["input"]]
    assert run["stop_reason"] == "error"
    assert promises(owner)["not_checked"] == 0
    assert_no_driver_words(world, reply.text)


def test_a_decision_lost_at_its_commit_says_nobody_knows(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal = add_category(world, owner)
    cut_at_commit(world, monkeypatch, number=2)  # the first only looks the proposal up
    reply = owner.post(f"/api/proposals/{proposal}/approve")
    assert reply.status_code == 409 and "check whether" in reply.json()["error"]
    (error,) = own_errors(world)
    assert error.message == "outcome unknown: the database connection was lost"
    assert_no_driver_words(world, reply.text)


def fail_to_write(monkeypatch: pytest.MonkeyPatch, *types: type[Any]) -> None:
    """The disk is full, but only for these events."""
    real = TraceWriter.emit

    def emit(self: TraceWriter, event_type: type[Any], **fields: Any) -> Any:
        if event_type in types:
            raise TraceError(28, "No space left on device")
        return real(self, event_type, **fields)

    monkeypatch.setattr(TraceWriter, "emit", emit)


def test_a_lost_database_and_a_full_disk_still_do_not_say_nothing_was_done(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut_at_commit(world, monkeypatch)
    fail_to_write(monkeypatch, ErrorEvent, RunEnd)
    reply = owner.post("/api/queue/refresh", {})
    assert reply.status_code == 503 and SAVING in reply.json()["error"]


@pytest.mark.parametrize(
    ("path", "body", "event"),
    [("import", IMPORT, Notice), ("import", IMPORT, RunEnd), ("queue/refresh", {}, RunEnd)],
)
def test_work_that_was_saved_is_not_called_undone_when_its_trace_fails(
    world: World,
    owner: Browser,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    body: dict[str, Any],
    event: type[Any],
) -> None:
    fail_to_write(monkeypatch, event)
    before = world.value("select count(*) from import_batch")
    reply = owner.post(f"/api/{path}", body)
    assert reply.status_code == 500 and "the work itself was saved" in reply.json()["error"]
    if path == "import":
        assert world.value("select count(*) from import_batch") == before + 1


def test_names_that_take_too_long_are_not_called_an_outage(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(*_: Any) -> QueryResult:
        raise QueryTimedOut("server_timeout")

    monkeypatch.setattr("household_finance.spend.run_generated_sql", slow)
    reply = owner.post("/api/ask", {"question": "How much did I spend in 2026?"}).json()
    assert reply["error"].endswith("the database took too long. Try again.")
    assert [e.message for e in own_errors(world)] == [reply["error"]]


def test_an_unexpected_failure_leaves_its_type_and_nothing_else(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> None:
        raise KeyError("SECRET merchant")

    monkeypatch.setattr("redoubt.api.app.list_pending", broken)
    reply = owner.http.get("/api/proposals")
    assert reply.status_code == 500
    (error,) = errors(world)
    assert (error.where, error.message) == ("GET /api/proposals", "unexpected KeyError")
    assert "SECRET" not in reply.text
    assert all("SECRET" not in path.read_text() for path in world.traces.glob("*/*.jsonl"))
    assert promises(owner)["not_checked"] == 0


def test_a_failure_is_still_explained_when_the_trace_folder_is_closed_off(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> None:
        raise KeyError

    monkeypatch.setattr("redoubt.api.app.list_pending", broken)
    owner.http.get("/api/proposals")  # opens the server's log
    (folder,) = {path.parent for path in world.traces.glob("*/*.jsonl")}
    folder.chmod(0)
    try:
        reply = owner.http.get("/api/proposals")
    finally:
        folder.chmod(0o700)
    assert reply.status_code == 500 and "the server failed" in reply.json()["error"]


def test_a_failure_before_an_endpoint_is_found_is_traced(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> None:
        raise KeyError("SECRET")

    monkeypatch.setattr("fastapi.routing.APIRoute.matches", broken)
    assert owner.http.get("/api/proposals").status_code == 500
    (error,) = errors(world)
    assert (error.where, error.message) == ("GET", "unexpected KeyError")


def test_a_database_that_never_answers_is_given_up_on(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("redoubt.db.settings.CONNECT_SECONDS", 2)
    with socket.create_server(("127.0.0.1", 0)) as silent:
        settings = replace(world.settings, port=silent.getsockname()[1])
        down = create_app(replace(world.services, settings=settings))
        http = TestClient(down, base_url=HERE, raise_server_exceptions=False)
        started = time.monotonic()
        assert http.get("/api/session").status_code == 503
    assert time.monotonic() - started < 8
    assert [e.where for e in errors(world)] == ["GET /api/session"]


def test_an_error_that_could_not_be_written_does_not_use_up_the_limit(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "MAX_ERRORS_TRACED", 1)
    down = without_database(world, owner)
    aside = world.traces.with_name("aside")
    world.traces.rename(aside)
    world.traces.write_text("a file where the folder should be")
    down.http.get("/api/runs")
    world.traces.unlink()
    aside.rename(world.traces)
    down.http.get("/api/runs")
    assert len(errors(world)) == 1


def test_an_outage_does_not_count_as_a_refusal(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "MAX_ERRORS_TRACED", 1)
    monkeypatch.setattr(app_module, "list_pending", broken_connection)
    for _ in range(2):
        assert owner.http.get("/api/proposals").status_code == 503
    facts = promises(owner)
    assert facts["blocks"] == {"items": [], "total": 0, "more": False}
    assert facts["not_checked"] == 0


def broken_connection(*_: object) -> None:
    raise psycopg.OperationalError("the connection was lost")


# --- memory ---


def test_a_members_notes_are_theirs_in_the_browser_too(world: World, owner: Browser) -> None:
    note = {"type": "preference", "text": "Marigold Clinic is expected"}
    assert owner.post("/api/memory", note).status_code == 200
    (entry,) = owner.http.get("/api/memory").json()["entries"]
    assert entry["text"] == note["text"] and entry["agent"] is None
    assert owner.post(f"/api/memory/{entry['id']}/unshare").status_code == 200
    assert owner.http.get("/api/memory").json()["entries"][0]["agent"] == "spend_analyst"

    viewer = world.add_viewer()
    owner.become(viewer)
    assert owner.http.get("/api/memory").json()["entries"] == []
    for action in ("delete", "share", "unshare"):
        reply = owner.post(f"/api/memory/{entry['id']}/{action}")
        assert reply.status_code == 400 and "no such memory" in reply.json()["error"]
    for path in ("/api/proposals", "/api/runs", "/api/promises"):
        assert "Marigold" not in owner.http.get(path).text
    assert owner.post("/api/memory", note).status_code == 200  # a viewer keeps their own

    owner.become(str(world.owner()))
    assert owner.post(f"/api/memory/{entry['id']}/delete").status_code == 200
    assert owner.http.get("/api/memory").json()["entries"] == []
    traces = "".join(p.read_text() for p in world.traces.glob("*/*.jsonl"))
    assert "Marigold" not in traces


def test_memory_needs_a_chosen_member_and_a_known_type(world: World, owner: Browser) -> None:
    assert owner.post("/api/memory", {"type": "nonsense", "text": "x"}).status_code == 400
    assert owner.post("/api/memory", {"type": "alias", "text": "x" * 301}).status_code == 422
    world.add_viewer()
    stranger = Browser(world.app)
    assert stranger.http.get("/api/memory").status_code == 401
    assert stranger.post("/api/memory", {"type": "alias", "text": "x"}).status_code == 401


def test_suggested_categories_are_changed_and_approved_in_the_browser(
    world: World, owner: Browser
) -> None:
    def form() -> dict[str, Any]:
        forms = owner.http.get("/api/pack").json()["forms"]
        return next(f for f in forms if f["name"] == "suggested")

    assert form()["fields"] == []  # so the page shows no form
    payload = {
        "job": str(uuid4()),
        "categories": [
            {"name": "Groceries", "stores": ["FRESH MART TORONTO"]},
            {"name": "Pets", "stores": ["NOT HERE"]},
        ],
    }
    member = next(m for m in list_members(world.conn) if m.id == world.owner())
    kind = "add_suggested_categories"
    old = propose(world.conn, member, world.traces, kind, payload, "r", "test", 2)
    fields = form()["fields"]
    assert [(f["label"], f["default"], f["required"]) for f in fields] == [
        ("Groceries", "Groceries", False),
        ("Pets", "Pets", False),
    ]
    values = {fields[0]["name"]: "Food", fields[1]["name"]: ""}
    made = owner.post("/api/forms/suggested", {"values": values})
    assert made.status_code == 200, made.text
    (left,) = owner.http.get("/api/proposals").json()["proposals"]
    assert left["id"] == made.json()["proposal"]
    assert [c["name"] for c in left["payload"]["categories"]] == ["Food"]
    assert world.value(f"select status from proposal where id = '{old}'") == "rejected"
    # The form that was open before is about a list that is gone.
    late = owner.post("/api/forms/suggested", {"values": values})
    assert late.status_code == 400 and "no longer waiting" in late.json()["error"]
    assert owner.post(f"/api/proposals/{left['id']}/approve").status_code == 200
    items = owner.http.get("/api/queue").json()["items"]
    assert sum(i["suggested"] == "Food" for i in items) == 2


def test_an_import_says_where_categories_come_from(world: World) -> None:
    browser = Browser(world.app)
    assert "redoubt category suggest" in str(browser.post("/api/import", IMPORT).json()["lines"])
    browser.reload()
    browser.post(f"/api/proposals/{add_category(world, browser)}/approve")
    assert "category suggest" not in str(browser.post("/api/import", IMPORT).json()["lines"])


def test_a_viewer_can_not_change_the_suggested_list(world: World, owner: Browser) -> None:
    payload = {"job": str(uuid4()), "categories": [{"name": "Food", "stores": ["FRESH MART"]}]}
    member = next(m for m in list_members(world.conn) if m.id == world.owner())
    kind = "add_suggested_categories"
    old = propose(world.conn, member, world.traces, kind, payload, "r", "test", 1)
    owner.become(world.add_viewer())
    reply = owner.post("/api/forms/suggested", {"values": {f"{old}/Food": "Mine"}})
    assert reply.status_code == 400 and "only an owner" in reply.json()["error"]
    rows = world.conn.execute("select id, status from proposal").fetchall()
    assert rows == [(old, "pending")]


def test_a_change_in_the_browser_loses_to_a_faster_one(
    world: World, owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {"job": str(uuid4()), "categories": [{"name": "Food", "stores": ["FRESH MART"]}]}
    member = next(m for m in list_members(world.conn) if m.id == world.owner())
    kind = "add_suggested_categories"
    old = propose(world.conn, member, world.traces, kind, payload, "r", "test", 1)
    real = app_module.create_proposal

    def after_someone_approved(*args: Any, **more: Any) -> UUID:
        with world.settings.connect(APP_ROLE, autocommit=True) as conn:
            assert approve(conn, KINDS, old, member.id, world.traces).status == "done"
        return real(*args, **more)

    monkeypatch.setattr(app_module, "create_proposal", after_someone_approved)
    reply = owner.post("/api/forms/suggested", {"values": {f"{old}/Food": "Mine"}})
    assert reply.status_code == 409 and "look at it again" in reply.json()["error"]
    assert owner.http.get("/api/proposals").json()["proposals"] == []
