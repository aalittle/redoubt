"""The web server, attacked the way a hostile page in the same browser would.

Every request goes through `create_app`, the whole production server, as raw HTTP headers.
"""

import base64
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from household_finance.kinds import KINDS
from household_finance.screens import SURFACE
from household_finance.spend import build_pack
from psycopg.rows import TupleRow
from pydantic import BaseModel, ConfigDict
from starlette.websockets import WebSocketDisconnect

from redoubt.agents import AgentSpec
from redoubt.api import app as app_module
from redoubt.api import command
from redoubt.api.app import Services, create_app
from redoubt.api.guard import COOKIE, Guard, csrf_token
from redoubt.api.session import new_cookie, read_session
from redoubt.api.static import StaticFile, load_static, script_hashes
from redoubt.approvals import ProposalKind, create_proposal
from redoubt.ask import WEEK1_MEMBERSHIP, Caller, run_reading
from redoubt.cli import main
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.reading import Reader
from redoubt.signing import derive_key
from redoubt.trace import TraceWriter, read_trace, trace_path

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

        self.services = Services(
            settings=settings,
            kinds={**KINDS, "own_note": OWN_NOTE},
            surface=SURFACE,
            asker=asker,
            trace_root=self.traces,
            master_key=KEY,
            port=PORT,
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


def test_a_form_post_and_a_huge_or_unsized_body_are_refused(owner: Browser) -> None:
    url = "/api/queue/refresh"
    form = owner.http.post(url, data={"a": "b"}, headers=owner.headers())
    assert form.status_code == 415
    json_type = {**owner.headers(), "content-type": "application/json"}
    huge = owner.http.post(url, headers={**json_type, "content-length": "99999999"}, content=b"{}")
    assert huge.status_code == 413
    unsized = owner.http.post(url, headers=json_type, content=iter([b"{}"]))
    assert unsized.status_code == 411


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
    assert world.blocks().count('"what":"web"') == 3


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
        ("/api/queue/decide", {"items": [item]}),
        ("/api/queue/correct", item),
        ("/api/queue/reject", {"ids": [txn]}),
        ("/api/forms/category", {"values": {"names": "X"}}),
        ("/api/import", IMPORT),
    ):
        reply = owner.post(path, body)
        assert reply.status_code in (400, 403) and "only an owner" in reply.json()["error"], path
    assert world.value("select count(*) from category") == 0
    assert world.value("select count(*) from import_batch") == 1
    assert world.value("select status from proposal") == "pending"


def test_a_demoted_owner_is_a_viewer_at_once(world: World, owner: Browser) -> None:
    proposal = add_category(world, owner)
    world.conn.execute("update membership set role = 'viewer'")
    assert owner.post(f"/api/proposals/{proposal}/approve").status_code == 403


def test_runs_are_filtered_by_member(world: World, owner: Browser) -> None:
    viewer = world.add_viewer()
    mine = owner.post("/api/ask", {"question": "What did I spend in total in 2026?"}).json()
    agent, reader = world.services.asker()
    _, cli_path = run_reading("from the cli", agent, reader, [], world.traces)
    cli_run = cli_path.stem
    listed = {run["id"] for run in owner.http.get("/api/runs").json()["runs"]}
    assert {mine["run_id"], cli_run} <= listed
    assert owner.http.get(f"/api/runs/{mine['run_id']}").status_code == 200

    owner.become(viewer)
    assert owner.http.get("/api/runs").json()["runs"] == []
    for run in (mine["run_id"], cli_run, str(uuid4())):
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
    owner.become(viewer)
    assert owner.http.get(f"/api/runs/{proposal}").status_code == 200


# --- the flows the screens use ---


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
    corrected = owner.post("/api/queue/correct", fixed).json()
    assert corrected["changes"] == 1 and corrected["proposal"]
    stale = owner.post("/api/queue/correct", {**fixed, "choice": "Groceries"})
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
    (decision,) = owner.http.get(f"/api/runs/{proposal}").json()["sections"]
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


def test_text_loses_its_control_characters(world: World, owner: Browser) -> None:
    world.conn.execute("update txn set norm_description = %s", ("a\x1b[2Jb\u202ec",))
    assert {i["label"] for i in owner.http.get("/api/queue").json()["items"]} == {"abc"}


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
    agent, reader = world.services.asker()
    _, path = run_reading("q", agent, reader, [], world.traces, caller=Caller(world.owner()))
    start = read_trace(path)[0]
    assert start.type == "run_start" and start.membership_id == world.owner()
    _, path = run_reading("q", agent, reader, [], world.traces)
    start = read_trace(path)[0]
    assert start.type == "run_start" and start.membership_id == WEEK1_MEMBERSHIP
