"""The JSON API behind the web UI.

Endpoints are plain `def`, so FastAPI runs each on a worker thread and the synchronous database
code can't block the server. Every request opens its own connection, as the CLI does.

Every value sent to the browser is data. The frontend shows it as text and nothing else.
"""

import base64
import binascii
import threading
from collections import Counter
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

import psycopg
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from redoubt.agents import AgentSpec, PackSpec
from redoubt.api.agent import agent_json
from redoubt.api.guard import COOKIE, Guard, csrf_token, policy, read_cookies
from redoubt.api.promises import NO_MORE, report, start_of_today
from redoubt.api.runs import list_runs, may_correct, show_run
from redoubt.api.session import LIFETIME, Session, new_cookie, read_session
from redoubt.api.static import StaticFile
from redoubt.approvals import (
    Connection,
    How,
    Kinds,
    Outcome,
    PendingProposal,
    ProposalError,
    approve,
    create_proposal,
    list_pending,
    reject,
    saved_changes,
    take_place_of,
)
from redoubt.ask import Caller, ReadingResult, identify, run_reading
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.errors import (
    LOST,
    LOST_WHILE_SAVING,
    database_errors_traced,
    describe,
    is_lost,
)
from redoubt.db.settings import DbSettings
from redoubt.injection import strip_controls, strip_controls_value
from redoubt.members import Member, list_members
from redoubt.memory import MAX_TEXT, Entry, MemberMemory, MemorySetup, MemoryUnavailable
from redoubt.people import ADD_MEMBER, asked_for
from redoubt.providers.base import ModelProvider
from redoubt.reading import Reader
from redoubt.screens import hear, open_rows, open_screen
from redoubt.sessions import SessionError
from redoubt.signing import derive_key
from redoubt.surface import (
    FileQuestion,
    Hears,
    PackSurface,
    Picks,
    QueueChoice,
    Record,
    Screen,
    SignedChoices,
    SurfaceError,
)
from redoubt.tools import Role
from redoubt.trace import (
    Blocked,
    ErrorEvent,
    Notice,
    SavedWithoutTrace,
    TraceError,
    TraceWriter,
    trace_path,
)
from redoubt.visits import look

MAX_BLOCKS_TRACED = 200  # for each reason: a page that keeps trying must not fill the disk
MAX_ERRORS_TRACED = 20  # for each endpoint and reason, each day


@dataclass(frozen=True)
class Services:
    """Everything the server needs, passed in rather than looked up, so tests can supply it."""

    settings: DbSettings
    kinds: Kinds
    surface: PackSurface
    # Built for each question, because it holds the names in the data and an import adds some.
    asker: Callable[[], tuple[AgentSpec, Reader]]
    trace_root: Path
    master_key: bytes
    port: int
    static: Mapping[str, StaticFile]
    memory: MemorySetup = field(default_factory=MemorySetup)
    # The pack's name, its screens and its letter. Built each time one is opened, for the same
    # reason.
    screens: Callable[[], tuple[str, Sequence[Screen]]] = lambda: ("", ())
    tests: Path | None = None  # where `redoubt evals` saves its results
    # The model on this Mac, which loads when it is first asked, and the pack it is asked for.
    local: ModelProvider | None = None
    pack: Callable[[], PackSpec] | None = None
    # Why that model can't be asked, or None if nothing is known to be wrong with it.
    no_model: Callable[[], str | None] = lambda: None


def _storable(text: str) -> str:
    """Postgres can't store NUL, and half a surrogate pair can't be encoded at all."""
    if "\0" in text or any("\ud800" <= char <= "\udfff" for char in text):
        raise ValueError("the text holds a character that can't be stored")
    return text


Text = Annotated[str, AfterValidator(_storable)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChooseMember(_Body):
    member: UUID


class PersonBody(_Body):
    name: Text = Field(max_length=200)
    role: Role


class Decision(_Body):
    note: Text | None = Field(default=None, max_length=500)


class ChoiceBody(_Body):
    id: Text = Field(max_length=100)
    current: Text | None = Field(max_length=200)
    choice: Text = Field(max_length=200)

    def value(self) -> QueueChoice:
        return QueueChoice(self.id, self.current, self.choice)


class DecideQueue(_Body):
    items: list[ChoiceBody] = Field(min_length=1, max_length=20_000)


class DecideForNextTime(DecideQueue):
    values: dict[Text, Text]


class SignedBody(DecideQueue):
    how: How
    values: dict[Text, Text] | None = None

    def signed(self) -> SignedChoices:
        return SignedChoices(self.how, [item.value() for item in self.items], self.values)


class SignQueue(_Body):
    signature: UUID  # made by the page, so that it can ask about it if the reply is lost
    signed: list[SignedBody] = Field(min_length=1, max_length=5000)
    changes: int = Field(ge=1)  # the number on the button


class TakeBack(_Body):
    signature: UUID
    changes: int = Field(ge=1)  # as the page showed it


class GuessQueue(_Body):
    asked: list[Text] = Field(max_length=20_000)


class RejectQueue(_Body):
    ids: list[Text] = Field(min_length=1, max_length=20_000)


class FormBody(_Body):
    values: dict[Text, Text]


class ImportBody(_Body):
    values: dict[Text, Text]
    data: str  # base64
    sure: bool = False  # the person has seen how their answers read this file


class Typed(_Body):
    text: Text = Field(min_length=1, max_length=500)


class AskBody(_Body):
    question: Text = Field(min_length=1, max_length=2000)
    corrections: dict[Text, Text] = Field(default_factory=dict[str, str])
    corrects: UUID | None = None  # the run these corrections are for


class NoteBody(_Body):
    type: Text = Field(max_length=100)
    text: Text = Field(min_length=1, max_length=MAX_TEXT)
    private: bool = False  # for one agent only


@dataclass(frozen=True)
class Work:
    """How a piece of work in the background is going."""

    state: Literal["idle", "working", "done"] = "idle"
    asked: int = 0
    of: int = 0
    message: str = ""  # once done: what the person should know


class Background:
    """One piece of work at a time, in a thread of its own, which the page asks after."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._work = Work()
        self._stop = False

    def now(self) -> Work:
        with self._lock:
            return self._work

    def stop(self) -> None:
        with self._lock:
            self._stop = True

    def start(self, work: Callable[[Callable[[int, int], bool]], str]) -> bool:
        """False if something is being done already."""
        with self._lock:
            if self._work.state == "working":
                return False
            self._work, self._stop = Work("working"), False

        def watch(asked: int, of: int) -> bool:
            with self._lock:
                self._work = Work("working", asked, of)
                return not self._stop

        def run() -> None:
            message = "It could not finish."
            try:
                message = work(watch)
            finally:
                with self._lock:
                    self._work = Work("done", message=message)

        # A daemon, so that Ctrl-C ends the server without waiting for the model.
        threading.Thread(target=run, daemon=True, name="starting list").start()
        return True


class _NoDatabase(Exception):
    """Internal: a request could not connect to the database, so it did nothing."""


class ServerLog:
    """One trace file for what happened outside a run: refusals, profile switches, and requests
    that failed because of the database."""

    def __init__(self, root: Path) -> None:
        self.id = uuid4()
        self._root = root
        self._lock = threading.Lock()
        self._writer: TraceWriter | None = None
        self._counts: Counter[str] = Counter()
        self._errors: Counter[tuple[date, str, str]] = Counter()
        self._last_lost: datetime | None = None

    def lost_since(self, since: datetime) -> bool:
        """Was anything refused since then that is not in the trace?"""
        with self._lock:
            return self._last_lost is not None and self._last_lost >= since

    def lost(self) -> None:
        """Something was refused or failed, and the trace of it could not be written."""
        with self._lock:
            self._last_lost = datetime.now(UTC)

    def blocked(self, why: str) -> None:
        """Counted per reason, so that a page sending one kind of junk can't hide the others."""
        with self._lock:
            self._counts[why] += 1
            count = self._counts[why]
            if count > MAX_BLOCKS_TRACED:
                self._last_lost = datetime.now(UTC)
                return
            last = NO_MORE if count == MAX_BLOCKS_TRACED else ""
            # The request is refused either way, so a failed trace is no reason to let it through.
            try:
                self._open().emit(Blocked, what="web", detail=f"{why}{last}")
            except TraceError:
                self._last_lost = datetime.now(UTC)

    def failed(self, where: str, why: str) -> None:
        """A request that failed. Limited by day, not for good, or one long outage would use up
        the limit and every later one would leave nothing."""
        with self._lock:
            today = datetime.now(UTC).date()
            count = self._errors[today, where, why] + 1
            if count > MAX_ERRORS_TRACED:
                return
            last = " (no more of these are recorded today)" if count == MAX_ERRORS_TRACED else ""
            # The person gets the message about the database either way.
            with suppress(TraceError):
                self._open().emit(ErrorEvent, where=where, message=f"{why}{last}", recoverable=True)
                self._errors[today, where, why] = count  # only what was really written counts

    def switched(self, member: Member) -> None:
        with self._lock:
            self._open().emit(Notice, text=f"this browser is now {member.id} ({member.role})")

    def _open(self) -> TraceWriter:
        if self._writer is not None and not _readable(self._writer.path):
            # Deleted or closed off while open. Writes would still succeed, and nobody could read
            # them.
            self._last_lost = datetime.now(UTC)
            self._writer.close()
            self._writer = None
        if self._writer is None:
            path = trace_path(self._root, self.id, datetime.now(UTC).date())
            self._writer = TraceWriter(path, self.id)
        return self._writer


def _readable(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:  # its folder can't be opened. An error handler asks this, so it must not fail
        return False


# What the page says at the top until it is over, and not only beside what was pressed. "database":
# nothing was done. "unsure": it may have been saved.
Trouble = Literal["database", "unsure"]


def _error(status: int, message: str, trouble: Trouble | None = None) -> JSONResponse:
    body = {"error": strip_controls(message)}
    if trouble is not None:
        body["trouble"] = trouble
    return JSONResponse(body, status_code=status)


def create_app(services: Services) -> Guard:
    """The whole server. Returns the guard, not the app inside it, so nothing can run it bare."""
    cookie_key = derive_key(services.master_key, "redoubt/cookie/v1")
    csrf_key = derive_key(services.master_key, "redoubt/csrf/v1")
    # FastAPI's own docs pages load scripts from a CDN, so they are off.
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    surface = services.surface
    types = services.memory.types
    log = ServerLog(services.trace_root)

    @contextmanager
    def database() -> Generator[Connection]:
        try:
            conn = services.settings.connect(APP_ROLE, autocommit=True)
        except psycopg.OperationalError as error:
            raise _NoDatabase from error  # nothing was done yet, unlike an error further on
        with conn:
            yield conn

    def session_of(request: Request) -> tuple[str | None, Session | None]:
        """The first cookie that we signed, whatever else came with it."""
        for cookie in read_cookies(request.headers.get("cookie", "")):
            session = read_session(cookie_key, cookie)
            if session is not None:
                return cookie, session
        return None, None

    def owner_of(conn: Connection, request: Request, action: str) -> Member:
        member = member_of(conn, request)
        if member.role != "owner":
            raise HTTPException(403, f"only an owner may {action}")
        return member

    def member_of(conn: Connection, request: Request) -> Member:
        """The member this browser chose, with the role the database gives them now."""
        _, session = session_of(request)
        if session is not None and session.member is not None:
            for member in list_members(conn):
                if member.id == session.member:
                    return member
        raise HTTPException(401, "choose who you are first")

    def set_cookie(response: Response, value: str) -> None:
        # Not `secure`: that needs https, and this never leaves the machine.
        response.set_cookie(
            COOKIE, value, max_age=LIFETIME, httponly=True, samesite="strict", path="/"
        )

    # --- who is this ---

    @app.get("/api/session")
    def get_session(request: Request, response: Response) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        cookie, session = session_of(request)
        with database() as conn:
            members = list_members(conn)
        chosen = None if session is None else session.member
        current = next((m for m in members if m.id == chosen), None)
        if cookie is None or session is None or (current is None and len(members) == 1):
            current = members[0] if len(members) == 1 else None  # only one person it could be
            cookie = new_cookie(cookie_key, None if current is None else current.id)
            set_cookie(response, cookie)
        return {
            "members": [_member(m) for m in members],
            "member": None if current is None else _member(current),
            "csrf": csrf_token(csrf_key, cookie),
        }

    @app.post("/api/session")
    def choose_member(body: ChooseMember, response: Response) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        with database() as conn:
            member = next((m for m in list_members(conn) if m.id == body.member), None)
        if member is None:
            raise HTTPException(404, "no such member")
        log.switched(member)
        cookie = new_cookie(cookie_key, member.id)
        set_cookie(response, cookie)
        return {"member": _member(member), "csrf": csrf_token(csrf_key, cookie)}

    @app.post("/api/people")
    def add_person(body: PersonBody, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        """Only asks. The person is added when an owner approves it, as with any other change."""
        trace_id = uuid4()
        path = trace_path(services.trace_root, trace_id, datetime.now(UTC).date())
        with database() as conn:
            member = owner_of(conn, request, "add a person")
            wanted = asked_for(conn, body.name, body.role)
            with (
                TraceWriter(path, trace_id) as trace,
                database_errors_traced(trace, "propose a person"),
            ):
                proposal = create_proposal(
                    conn,
                    services.kinds,
                    trace,
                    kind=ADD_MEMBER.name,
                    payload=wanted.model_dump(mode="json"),
                    reason="added by hand",
                    proposed_by=member.id,
                    source="web form: people",
                    affected_rows=2,  # the person, and their place in the household
                )
        return {"proposal": str(proposal)}

    # --- proposals ---

    @app.get("/api/proposals")
    def proposals(request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        with database() as conn:
            member = member_of(conn, request)
            pending = list_pending(conn, services.kinds, member.id)
        return {"proposals": [_proposal(p) for p in pending]}

    @app.post("/api/proposals/{proposal_id}/{action}")
    def decide(  # pyright: ignore[reportUnusedFunction]
        proposal_id: UUID, action: Literal["approve", "reject"], body: Decision, request: Request
    ) -> JSONResponse:
        run = approve if action == "approve" else reject
        with database() as conn:
            member = member_of(conn, request)
            root = services.trace_root
            return _outcome(run(conn, services.kinds, proposal_id, member.id, root, body.note))

    # --- the pack's queue, forms and importer ---

    @app.get("/api/pack")
    def pack(request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        importer = surface.importer
        with database() as conn:
            if list_members(conn):
                member_of(conn, request)
            result = {
                "queue": None if surface.queue is None else {"title": surface.queue.title},
                "forms": [
                    {
                        "name": form.name,
                        "title": form.title,
                        "fields": [asdict(f) for f in form.fields(conn)],
                    }
                    for form in surface.forms
                ],
                "importer": None
                if importer is None
                else {
                    "title": importer.title,
                    "fields": [asdict(f) for f in importer.fields(conn)],
                },
                "starting": surface.starting is not None,
                "screens": [{"name": s.name, "title": s.title} for s in surface.screens],
                "letter": None if surface.letter is None else {"name": surface.letter.name},
                "asking": None if surface.asking is None else surface.asking.name,
                "wording": asdict(surface.wording),
                "no_model": services.no_model(),
            }
        return strip_controls_value(result)

    def screen_for(name: str, pick: str | None, request: Request) -> tuple[Screen, str, Caller]:
        with database() as conn:
            member = member_of(conn, request)
            try:
                caller = identify(conn, member, "web")
            except SessionError as error:
                raise HTTPException(503, str(error)) from None
        pack, screens = services.screens()
        found = next((s for s in screens if s.name == name), None)
        if found is None:
            raise HTTPException(404, "no such screen")
        if pick is not None:
            found = found.picked(pick) if isinstance(found, Picks) else None
            if found is None:
                raise HTTPException(404, "no such choice on this screen")
        return found, pack, caller

    @app.get("/api/screens/{name}")
    def screen(  # pyright: ignore[reportUnusedFunction]
        name: str, request: Request, pick: str | None = None
    ) -> dict[str, Any]:
        found, pack, caller = screen_for(name, pick, request)
        return strip_controls_value(open_screen(found, pack, services.trace_root, caller=caller))

    @app.get("/api/screens/{name}/{question}")
    def screen_rows(  # pyright: ignore[reportUnusedFunction]
        name: str, question: str, request: Request, pick: str | None = None
    ) -> dict[str, Any]:
        found, pack, caller = screen_for(name, pick, request)
        shown = open_rows(found, pack, question, services.trace_root, caller=caller)
        if shown is None:
            raise HTTPException(404, "no such question on this screen")
        return strip_controls_value(shown)

    @app.post("/api/screens/{name}/typed")
    def typed(  # pyright: ignore[reportUnusedFunction]
        name: str, body: Typed, request: Request
    ) -> dict[str, Any]:
        """Which sentence the typed words fill in. No model runs, and nothing is answered yet."""
        found, pack, caller = screen_for(name, None, request)
        if not isinstance(found, Hears):
            raise HTTPException(404, "nothing can be typed on this screen")
        reply = hear(found, pack, body.text, services.trace_root, caller=caller)
        return strip_controls_value(reply)

    @app.post("/api/visit")
    def visit(request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        """What changed since this member last looked. It also notes that they are looking now, so
        it is a post: opening an address must change nothing."""
        with database() as conn:
            member = member_of(conn, request)
            this = look(conn, member.id)
            if this.since is None or surface.news is None:
                return {"since": None, "items": []}
            items = surface.news.since(conn, member.id, this.since, this.started)
        found = {"since": this.since.isoformat(), "items": [asdict(item) for item in items]}
        return strip_controls_value(found)

    @app.get("/api/agent")
    def agent(request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        with database() as conn:
            member = member_of(conn, request)
            record = Record() if surface.record is None else surface.record.read(conn)
            return strip_controls_value(agent_json(conn, record, member.id, services.tests))

    # --- the first list of groups ---

    first_list = Background()

    @app.get("/api/starting")
    def starting(request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        if surface.starting is None:
            raise HTTPException(404, "the installed packs have no starting list")
        now = first_list.now()  # first, so that a list made in between is not called missing
        with database() as conn:
            member_of(conn, request)
            view = surface.starting.view(conn)
        # A group's name comes back when it is saved, so it is sent as stored.
        shown = None
        if view is not None:
            groups = [{"name": g.name, "holds": strip_controls(g.holds)} for g in view.groups]
            shown = {**strip_controls_value(asdict(view)), "groups": groups}
        return {
            "title": surface.starting.title,
            "form": surface.starting.form,
            "model": services.local is not None and services.pack is not None,
            "work": strip_controls_value(asdict(now)),
            "view": shown,
        }

    @app.post("/api/starting/suggest")
    def suggest_starting(body: _Body, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        """Start asking the model, and answer at once: a browser may give up on a slow reply."""
        with database() as conn:
            member = owner_of(conn, request, "ask the model for a list")
        starter, local, pack = surface.starting, services.local, services.pack
        if starter is None or local is None or pack is None:
            raise HTTPException(409, "there is no local model to ask")

        def work(watch: Callable[[int, int], bool]) -> str:
            root, key = services.trace_root, services.master_key
            try:
                with database() as conn:
                    return starter.suggest(conn, member, root, pack(), local, key, watch)
            except (SurfaceError, SessionError) as error:
                return f"It could not finish: {error}."
            except Exception as error:  # nobody else hears of it, and its words can quote anything
                name = type(error).__name__
                log.failed("POST /api/starting/suggest", f"unexpected {name}")
                return "It could not finish. The terminal and the trace say more."

        if not first_list.start(work):
            raise HTTPException(409, "the model is making a list already")
        return {"started": True}

    @app.post("/api/starting/stop")
    def stop_starting(body: _Body, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        with database() as conn:
            owner_of(conn, request, "stop the model")
        first_list.stop()
        return {"stopping": True}

    def queue_of() -> Any:
        if surface.queue is None:
            raise HTTPException(404, "the installed packs have no review queue")
        return surface.queue

    @app.get("/api/queue")
    def queue(request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        with database() as conn:
            member_of(conn, request)
            view = queue_of().view(conn)
        # `id`, `current` and `suggested` come back in a decision, so they are sent as stored.
        items = [
            {
                **asdict(i),
                "group": strip_controls(i.group),
                "label": strip_controls(i.label),
                "detail": strip_controls(i.detail),
            }
            for i in view.items
        ]
        # The names as the items have them, so that the page can match the two.
        first = [
            {"group": strip_controls(g.group), "note": strip_controls(g.note)} for g in view.first
        ]
        return {
            "items": items,
            "choices": list(view.choices),
            "first": first,
            "sections": [asdict(section) for section in view.sections],
        }

    @app.post("/api/queue/refresh")
    def refresh_queue(body: _Body, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        with database() as conn:
            member = owner_of(conn, request, "look for suggestions")
            return {"message": queue_of().refresh(conn, member, services.trace_root)}

    @app.post("/api/queue/guess")
    def guess_queue(body: GuessQueue, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        """One short round of asking the local model. The page asks for the next one."""
        with database() as conn:
            member = owner_of(conn, request, "ask the model for suggestions")
            if services.local is None or services.pack is None:
                raise HTTPException(409, "there is no local model to ask")
            root, key, pack = services.trace_root, services.master_key, services.pack()
            try:
                found = queue_of().guess(conn, member, root, pack, services.local, key, body.asked)
            except SessionError as error:
                raise HTTPException(503, str(error)) from None
        failed = None if found.failed is None else strip_controls(found.failed)
        # `asked` comes back in the next round, so it is sent as it is.
        return {**asdict(found), "failed": failed}

    @app.post("/api/queue/decide")
    def decide_queue(body: DecideQueue, request: Request) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        choices = [item.value() for item in body.items]
        with database() as conn:
            member = member_of(conn, request)
            return _outcome(queue_of().decide(conn, member, services.trace_root, choices))

    @app.post("/api/queue/correct")
    def correct_queue(body: DecideQueue, request: Request) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        choices = [item.value() for item in body.items]
        with database() as conn:
            member = member_of(conn, request)
            outcome, proposal = queue_of().correct(conn, member, services.trace_root, choices)
        return _outcome(outcome, proposal=None if proposal is None else str(proposal))

    @app.post("/api/queue/next")
    def next_time(body: DecideQueue, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        """A post only because the rows would not fit in an address. It changes nothing."""
        choices = [item.value() for item in body.items]
        with database() as conn:
            member_of(conn, request)
            found = queue_of().next_time(conn, choices)
        if found is None:
            return {"next": None}
        # `values` comes back in the decision, so it is sent as it is.
        shown = strip_controls_value({"label": found.label, "lines": list(found.lines)})
        return {"next": {**shown, "values": dict(found.values)}}

    @app.post("/api/queue/decide-next")
    def decide_next(body: DecideForNextTime, request: Request) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        choices = [item.value() for item in body.items]
        with database() as conn:
            member = member_of(conn, request)
            root = services.trace_root
            return _outcome(
                queue_of().decide_for_next_time(conn, member, root, choices, body.values)
            )

    @app.post("/api/queue/sign")
    def sign_queue(body: SignQueue, request: Request) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        signed = [one.signed() for one in body.signed]
        with database() as conn:
            member = owner_of(conn, request, "sign")
            root = services.trace_root
            return _outcome(
                queue_of().sign(conn, member, root, body.signature, signed, body.changes)
            )

    @app.get("/api/queue/signed")
    def last_signed(request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        with database() as conn:
            member_of(conn, request)
            last = queue_of().last_signed(conn)
        if last is None:
            return {"last": None}
        at, by = last.at.isoformat(), strip_controls(last.by)
        return {"last": {"id": str(last.id), "at": at, "by": by, "changes": last.changes}}

    @app.post("/api/queue/take-back")
    def take_back(body: TakeBack, request: Request) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        with database() as conn:
            member = owner_of(conn, request, "take a signature back")
            root = services.trace_root
            return _outcome(queue_of().take_back(conn, member, root, body.signature, body.changes))

    @app.get("/api/queue/signed/{signature}")
    def signed_queue(signature: UUID, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        """What the record holds of a signature whose reply was lost."""
        with database() as conn:
            member = member_of(conn, request)
            return {"changes": saved_changes(conn, services.kinds, signature, member.id)}

    @app.post("/api/queue/reject")
    def reject_queue(body: RejectQueue, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        with database() as conn:
            member = owner_of(conn, request, "reject suggestions")
            return {"rejected": queue_of().reject(conn, member, services.trace_root, body.ids)}

    @app.post("/api/forms/{name}")
    def submit_form(name: str, body: FormBody, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        form = next((f for f in surface.forms if f.name == name), None)
        if form is None:
            raise HTTPException(404, "no such form")
        trace_id = uuid4()
        path = trace_path(services.trace_root, trace_id, datetime.now(UTC).date())
        with database() as conn:
            member = member_of(conn, request)
            draft = form.draft(conn, body.values)
            with (
                TraceWriter(path, trace_id) as trace,
                database_errors_traced(trace, "propose a change"),
            ):
                proposal = create_proposal(
                    conn,
                    services.kinds,
                    trace,
                    kind=draft.kind,
                    payload=draft.payload,
                    reason="added by hand",
                    proposed_by=member.id,
                    source=f"web form: {form.name}",
                    affected_rows=draft.affected_rows,
                )
            if draft.replaces is not None:
                outcome = take_place_of(
                    conn, services.kinds, draft.replaces, proposal, member.id, services.trace_root
                )
                if outcome.status != "done":
                    raise HTTPException(409, outcome.message)
        return {"proposal": str(proposal)}

    @app.post("/api/import")
    def import_file(body: ImportBody, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        if surface.importer is None:
            raise HTTPException(404, "the installed packs import no files")
        try:
            data = base64.b64decode(body.data, validate=True)
        except binascii.Error:
            raise HTTPException(400, "the file did not arrive whole") from None
        with database() as conn:
            # The first import creates the household, so nobody exists to be yet.
            member = owner_of(conn, request, "import a file") if list_members(conn) else None
            result = surface.importer.run(
                conn, member, services.trace_root, data, body.values, body.sure
            )
        if isinstance(result, FileQuestion):
            return strip_controls_value({"lines": [], "question": asdict(result)})
        return strip_controls_value({"lines": list(result), "question": None})

    # --- memory: always this member's own, whatever the address says ---

    def memory_of(conn: Connection, request: Request) -> MemberMemory:
        return MemberMemory(conn, member_of(conn, request).id, services.trace_root)

    @app.get("/api/memory")
    def memory(request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        with database() as conn:
            entries = memory_of(conn, request).list()
        return strip_controls_value(
            {"entries": [_entry(e) for e in entries], "types": [asdict(t) for t in types]}
        )

    @app.post("/api/memory")
    def add_memory(body: NoteBody, request: Request) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        agent = services.memory.agent_for(body.type, private=body.private)
        with database() as conn:
            own = memory_of(conn, request)
            return _outcome(own.add(services.kinds, body.type, body.text, agent))

    @app.post("/api/memory/{entry}/{action}")
    def change_memory(  # pyright: ignore[reportUnusedFunction]
        entry: UUID,
        action: Literal["delete", "share", "unshare"],
        body: _Body,
        request: Request,
    ) -> dict[str, Any]:
        with database() as conn:
            own = memory_of(conn, request)
            if action == "delete":
                own.delete(entry)
            elif action == "share":
                own.share(entry, types)
            else:
                name = next((e.type for e in own.list() if e.id == entry), None)
                if name is None:
                    raise MemoryUnavailable("there is no such memory, or that is done already")
                own.unshare(entry, services.memory.agent_for(name, private=True) or "")
        return {"status": "done"}

    # --- asking, and traces ---

    @app.post("/api/ask")
    def ask(body: AskBody, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        with database() as conn:
            member = member_of(conn, request)
            try:
                caller = identify(conn, member, "web")
            except SessionError as error:
                raise HTTPException(503, str(error)) from None
        # The same words for "no such run" and "not yours", as when opening one.
        if body.corrects is not None and not may_correct(
            services.trace_root, member, body.corrects
        ):
            raise HTTPException(404, "the question you are correcting has no trace; ask it again")
        agent, reader = services.asker()
        pairs = [f"{name}={value}" for name, value in body.corrections.items()]
        outcome, _ = run_reading(
            body.question,
            agent,
            reader,
            pairs,
            services.trace_root,
            caller=caller,
            corrects=body.corrects,
        )
        return _answer(outcome, reader.fields())

    @app.get("/api/runs")
    def runs(request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        with database() as conn:
            member = member_of(conn, request)
        return {"runs": list_runs(services.trace_root, member)}

    @app.get("/api/runs/{run_id}")
    def run(run_id: UUID, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        with database() as conn:
            member = member_of(conn, request)
            sections = show_run(conn, services.kinds, services.trace_root, member, run_id)
        if sections is None:
            raise HTTPException(404, "no such run")
        return {"sections": sections}

    @app.get("/api/promises")
    def promises(request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        since = start_of_today()
        with database() as conn:
            member = member_of(conn, request)
            facts = report(conn, services.kinds, services.trace_root, member, since)
        facts["blocks"]["more"] |= log.lost_since(since)
        return facts

    # --- the page itself ---

    @app.get("/{path:path}")
    def page(path: str) -> Response:  # pyright: ignore[reportUnusedFunction]
        found = services.static.get(f"/{path}")
        if found is None:
            raise HTTPException(404, "not found")
        headers = {"content-security-policy": policy(found.script_hashes)}
        return Response(found.body, media_type=found.media_type, headers=headers)

    # --- errors: one short line, never a stack trace or the request's own content ---

    def refused(_: Request, error: Exception) -> JSONResponse:
        return _error(400, str(error))

    for kind in (SurfaceError, ProposalError, MemoryUnavailable):
        app.add_exception_handler(kind, refused)

    @app.exception_handler(HTTPException)
    def http_error(_: Request, error: HTTPException) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        if error.status_code in (401, 403):
            log.blocked(str(error.detail))
        return _error(error.status_code, str(error.detail))

    @app.exception_handler(RequestValidationError)
    def invalid(_: Request, error: RequestValidationError) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return _error(422, "the request is not in the expected form")

    @app.exception_handler(TraceError)
    def no_trace(_: Request, error: TraceError) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        log.lost()
        saved = isinstance(error, SavedWithoutTrace)
        so = "but the work itself was saved" if saved else "so nothing was done"
        return _error(500, f"the trace can't be written ({error.strerror}), {so}")

    # What is traced is the endpoint as we wrote it, without the ids in the address. Not the
    # question, or the database's own words, which can quote data: nobody has checked who is asking.
    def endpoint(request: Request) -> str:
        route = request.scope.get("route")  # none if it failed before one was found
        return request.method if route is None else f"{request.method} {route.path}"

    @app.exception_handler(_NoDatabase)
    def no_database(request: Request, _: _NoDatabase) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        log.failed(endpoint(request), "could not connect to the database")
        return _error(
            503, "could not connect to the database. Is `docker compose up -d` running?", "database"
        )

    @app.exception_handler(psycopg.OperationalError)
    def database_failed(request: Request, error: psycopg.OperationalError) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        if not is_lost(error):  # it answered, e.g. a deadlock
            log.failed(endpoint(request), describe(error))
            return _error(503, "the database could not finish that. Try again.")
        # Lost partway. If it went during the commit, the change was saved. Don't guess.
        read = request.method == "GET"
        why = LOST if read else LOST_WHILE_SAVING
        log.failed(endpoint(request), why)
        return _error(503, f"{why}. Check before you try again.", "database" if read else "unsure")

    @app.exception_handler(Exception)
    def unexpected(request: Request, error: Exception) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        # Its type only. Its words can quote anything, and nobody has checked who is asking.
        log.failed(endpoint(request), f"unexpected {type(error).__name__}")
        return _error(500, "the server failed. Its terminal shows why.")

    return Guard(app, services.port, csrf_key, log.blocked, log.id)


def _member(member: Member) -> dict[str, str]:
    return {"id": str(member.id), "name": strip_controls(member.name), "role": member.role}


def _entry(entry: Entry) -> dict[str, Any]:
    expires = None if entry.expires_at is None else entry.expires_at.isoformat()
    changed = {"id": str(entry.id), "created_at": entry.created_at.isoformat()}
    return {**asdict(entry), **changed, "expires_at": expires}


def _proposal(proposal: PendingProposal) -> dict[str, Any]:
    return strip_controls_value(
        {
            "id": str(proposal.id),
            "kind": proposal.kind,
            "payload": proposal.payload,
            "summary": [list(line) for line in proposal.summary],
            "reason": proposal.reason,
            "by_model": proposal.by_model,
            "personal": proposal.personal,
            "source": proposal.source,
            "proposed_by": proposal.proposed_by,
            "affected_rows": proposal.affected_rows,
            "expires_at": proposal.expires_at.isoformat(),
        }
    )


def _outcome(outcome: Outcome, **extra: Any) -> JSONResponse:
    status = {"done": 200, "already": 200, "refused": 403, "failed": 409}[outcome.status]
    message = strip_controls(outcome.message)
    body = {"status": outcome.status, "message": message, "changes": outcome.changes, **extra}
    if status != 200:
        body["error"] = message
        if outcome.unsure:
            body["trouble"] = "unsure"
    return JSONResponse(body, status_code=status)


def _answer(outcome: ReadingResult, help_text: Mapping[str, str]) -> dict[str, Any]:
    reading, result = outcome.reading, outcome.result
    table = None if result is None else result.table
    return strip_controls_value(
        {
            "run_id": str(outcome.run_id),
            "error": outcome.error,
            "fields": []
            if reading is None
            else [
                {
                    "name": field.name,
                    "value": field.value,
                    "source": field.source,
                    "help": help_text.get(field.name, ""),
                }
                for field in reading.fields
            ],
            "missing": [] if reading is None else list(reading.missing),
            "sql": None if reading is None else reading.sql,
            "table": None
            if table is None
            else {"columns": list(table.columns), "rows": [list(row) for row in table.rows]},
            "truncated": result is not None and result.truncated,
        }
    )
