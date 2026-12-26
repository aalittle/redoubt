"""What the page says when something it needs is gone. Each test takes the real thing away: it stops
a server that was answering, closes the database, or deletes the model. The page's own code,
web/src/api.ts and web/src/trouble.ts, makes the requests, in the Node that comes with pyright."""

import json
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import nodejs_wheel
import pytest
import uvicorn
from fastapi.testclient import TestClient
from test_web import HERE, World, cut_at_commit
from test_web import owner as owner
from test_web import world as world

from redoubt.api.app import create_app
from redoubt.db.settings import SUPERUSER, DbSettings
from redoubt.providers.base import ProviderError
from redoubt.providers.mlx_local import MlxProvider

SRC = Path(__file__).resolve().parents[1] / "web" / "src"
NODE = Path(nodejs_wheel.__file__).parent / "bin" / "node"
# A browser adds the address, the cookie and the origin by itself. Node does not.
PAGE = """
import { createInterface } from "node:readline";
const [source, base] = process.argv.slice(1);
const real = globalThis.fetch;
let cookie = "";
globalThis.fetch = async (path, options) => {
  const headers = { ...options.headers, cookie, origin: base, "sec-fetch-site": "same-origin" };
  const reply = await real(base + path, { ...options, headers });
  const [set] = reply.headers.getSetCookie();
  if (set) cookie = set.split(";")[0];
  return reply;
};
const api = await import(source + "/api.ts");
const { WORDS } = await import(source + "/trouble.ts");
let trouble = null;
api.watchers.add((now) => { trouble = now; });
for await (const line of createInterface({ input: process.stdin })) {
  const { how, path, body, saves } = JSON.parse(line);
  let reply = null, error = null;
  try {
    if (how === "settled") api.settled();
    else reply = await (how === "get" ? api.get(path) : api.post(path, body, saves));
    if (path === "/api/session" && reply) api.setToken(reply.csrf);
  } catch (caught) { error = caught.message; }
  const title = trouble && WORDS[trouble].title;
  console.log(JSON.stringify({ reply, error, trouble, title }));
}
"""


class Server:
    """The whole production server on a port of its own, which can really be stopped."""

    def __init__(self, world: World) -> None:
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port: int = free.getsockname()[1]
        self.app = create_app(replace(world.services, port=self.port))
        self.start()

    def start(self) -> None:
        config = uvicorn.Config(
            self.app, host="127.0.0.1", port=self.port, log_level="critical", lifespan="off"
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        until = time.monotonic() + 10
        while not self.server.started:
            assert time.monotonic() < until, "the server did not start"
            time.sleep(0.02)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(10)
        assert not self.thread.is_alive()


class Tab:
    """The page's own requests, one at a time."""

    def __init__(self, server: Server) -> None:
        base = f"http://127.0.0.1:{server.port}"
        command = [str(NODE), "--input-type=module", "-e", PAGE, SRC.as_uri(), base]
        self.node = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )

    def _do(self, **what: Any) -> dict[str, Any]:
        assert self.node.stdin is not None and self.node.stdout is not None
        self.node.stdin.write(json.dumps(what) + "\n")
        self.node.stdin.flush()
        return json.loads(self.node.stdout.readline())

    def get(self, path: str) -> dict[str, Any]:
        return self._do(how="get", path=path)

    def post(self, path: str, body: object = None, *, saves: bool = True) -> dict[str, Any]:
        return self._do(how="post", path=path, body=body or {}, saves=saves)

    def settled(self) -> dict[str, Any]:
        return self._do(how="settled")


@pytest.fixture
def server(world: World, owner: object) -> Iterator[Server]:
    running = Server(world)
    yield running
    running.stop()


@pytest.fixture
def tab(server: Server) -> Iterator[Tab]:
    page = Tab(server)
    assert page.get("/api/session")["reply"]["member"]["role"] == "owner"
    yield page
    page.node.kill()
    page.node.communicate()


def open_database(settings: DbSettings, allowed: bool) -> None:
    """Close the real database to everyone, or open it again."""
    other = replace(settings, database="postgres")
    with other.connect(SUPERUSER, autocommit=True) as conn:
        name = settings.database
        conn.execute(f'alter database "{name}" allow_connections {str(allowed).lower()}'.encode())
        if not allowed:
            conn.execute(
                "select pg_terminate_backend(pid) from pg_stat_activity where datname = %s", (name,)
            )


def test_a_stopped_server_is_said_and_ends_when_it_is_back(server: Server, tab: Tab) -> None:
    assert tab.get("/api/proposals")["trouble"] is None
    server.stop()
    gone = tab.get("/api/proposals")
    assert gone["trouble"] == "stopped" and gone["reply"] is None
    assert gone["title"] == "Redoubt has stopped on this computer"
    server.start()
    back = tab.get("/api/proposals")
    assert back["trouble"] is None and back["reply"] == {"proposals": []}


def test_a_closed_database_is_not_an_empty_list(world: World, server: Server, tab: Tab) -> None:
    open_database(world.settings, False)
    try:
        for path in ("/api/proposals", "/api/queue", "/api/session", "/api/pack"):
            gone = tab.get(path)
            assert gone["trouble"] == "database" and gone["reply"] is None, path
        assert gone["title"].endswith("open your records")
        # Nothing was started, so there is no doubt about what was saved.
        assert tab.post("/api/memory", {"type": "x", "text": "y"})["trouble"] == "database"
    finally:
        open_database(world.settings, True)
    assert tab.get("/api/proposals")["trouble"] is None


def test_a_connection_lost_while_signing_stays_unknown_until_they_look(
    world: World, server: Server, tab: Tab, monkeypatch: pytest.MonkeyPatch
) -> None:
    form = {"values": {"names": "Groceries"}}
    proposal = tab.post("/api/forms/category", form)["reply"]["proposal"]
    with monkeypatch.context() as patch:
        cut_at_commit(world, patch, number=2)  # the first only looks the proposal up
        lost = tab.post(f"/api/proposals/{proposal}/approve")
    assert lost["trouble"] == "unsure" and "check whether" in lost["error"]
    assert lost["title"].endswith("know if that was saved")
    # The page reads its lists again by itself. That must not take the warning away.
    assert tab.get("/api/proposals")["trouble"] == "unsure"
    assert tab.settled()["trouble"] is None


def test_a_server_that_stops_while_saving_leaves_it_unknown(server: Server, tab: Tab) -> None:
    server.stop()
    assert tab.post("/api/session", {"member": str(uuid4())}, saves=False)["trouble"] == "stopped"
    assert tab.post("/api/queue/decide", {"items": []})["trouble"] == "unsure"
    assert tab.get("/api/session")["trouble"] == "unsure"


def test_a_refusal_is_not_trouble(server: Server, tab: Tab) -> None:
    refused = tab.post("/api/import", {"values": {}, "data": "not base64"})
    assert refused["error"] is not None and refused["trouble"] is None


def test_a_model_that_is_deleted_is_missing_and_the_rest_works(
    world: World, tmp_path: Path, owner: Any
) -> None:
    folder = tmp_path / "model"
    folder.mkdir()
    (folder / "config.json").write_text("{}")
    model = MlxProvider(folder)
    app = create_app(replace(world.services, no_model=model.missing))
    http = TestClient(app, base_url=HERE, cookies=owner.http.cookies)
    assert http.get("/api/pack").json()["no_model"] is None
    (folder / "config.json").unlink()
    assert http.get("/api/pack").json()["no_model"] == "it has not been downloaded"
    assert http.get("/api/screens/letter").json()["view"] is not None


def test_a_model_that_would_not_load_says_why_until_it_does(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text("{}")
    broken = True

    def build(_: Path) -> Any:
        if broken:
            raise ProviderError("could not load the model: MemoryError")
        return object()

    model = MlxProvider(tmp_path, backend_factory=build)
    assert model.missing() is None  # nobody has tried
    with pytest.raises(ProviderError):
        model._load()  # pyright: ignore[reportPrivateUsage]
    assert model.missing() == "could not load the model: MemoryError"
    broken = False
    model._load()  # pyright: ignore[reportPrivateUsage]
    assert model.missing() is None


def test_nothing_is_said_to_be_waiting_or_not_unless_it_was_read() -> None:
    """The only two places that say it. Each is behind a look that worked."""
    review = (SRC / "Review.tsx").read_text()
    lines = [line for line in review.splitlines() if "Nothing is waiting" in line]
    assert lines and all("&& read &&" in line for line in lines)
    talk = (SRC / "Talk.tsx").read_text()
    assert '{read ? "No questions yet.' in talk


def test_a_viewer_can_ask_and_keep_notes_of_their_own(world: World, owner: Any) -> None:
    owner.become(world.add_viewer())
    asked = owner.post("/api/ask", {"question": "How much did I spend in December 2026?"})
    assert asked.status_code == 200 and asked.json()["error"] is None
    kind = owner.http.get("/api/memory").json()["types"][0]["name"]
    assert owner.post("/api/memory", {"type": kind, "text": "mine"}).status_code == 200
    (note,) = owner.http.get("/api/memory").json()["entries"]
    assert note["text"] == "mine"
    assert owner.post(f"/api/memory/{note['id']}/delete").status_code == 200


def test_no_button_waits_for_an_owner_who_is_not_there() -> None:
    """A control that this person can't use is left out, and not shown greyed."""
    for path in SRC.rglob("*.tsx"):
        assert "|| !owner" not in path.read_text(), path.name
