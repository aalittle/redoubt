"""The only path for model-written SQL. See docs/technical-design.md §6 and ADR 0009.

Generated SQL is untrusted. The read role's grants are the boundary; everything here keeps the
harness safe from what that role can still do: run for a long time, return a huge result, or
leave something in the session for the next query to read.

Each call does this, on a connection of its own:

1. Check the session really is the pack's read role, in a read-only transaction.
2. Start the timer that cancels from outside at 5 seconds.
3. Probe: run `select * from (<sql>) as q limit 0` with prepare=True. This rejects several
   statements and gives us the column list.
4. Run a projection that cuts every value on the server, through a server-side cursor, one row
   at a time, until the row limit or the byte budget stops it.
5. ROLLBACK, then close the connection. The next query logs in again.

Values come back as text, whatever their SQL type. ADR 0009 says why.

Nothing here makes the output safe to show or to prompt with. Column names, values and error
messages are all model-influenced, so callers pass them through injection.py and render them as
plain text (CLAUDE.md rules 5 and 10).
"""

import contextlib
import os
import re
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import pairwise
from types import TracebackType
from typing import Literal, Self

import psycopg
from psycopg import errors
from psycopg.rows import TupleRow

from redoubt.db.bootstrap import APP_ROLE, MAINT_ROLE, OWNER_ROLE
from redoubt.db.settings import SUPERUSER, DbSettings
from redoubt.tools import BlockedBy

MAX_ROWS = 501
MAX_VALUE_CHARS = 1_000
MAX_RESULT_BYTES = 1_000_000
MAX_ERROR_CHARS = 1_000
TIMEOUT_SECONDS = 5.0

# Longer than any SQL the model should write. Also keeps _strip_trailing_semicolons, which runs
# before the timer starts, quick: some inputs take it time proportional to the length squared.
MAX_SQL_CHARS = 20_000
# For SQL that a pack's code wrote from a reading, which may carry a long list of names (ADR 0062).
# Its strings are all closed, so the scan takes time in proportion to the length.
MAX_READING_CHARS = 2_000_000

# How long a caller waits to log in. Separate from the timer, which covers only the query.
LOGIN_WAIT_SECONDS = 10.0
# How long a cancel gets to work before the timer cuts the connection.
HARD_STOP_GRACE_SECONDS = 1.0
CURSOR_NAME = "redoubt_generated_sql"

# Roles that can reach more than one pack's read surface. Model SQL must never run as these.
_NEVER_READ_ROLES = frozenset({SUPERUSER, OWNER_ROLE, APP_ROLE, MAINT_ROLE})


class QueryError(Exception):
    """The query did not produce a result.

    The message is capped in length, but a server error can quote values from the data. Treat it
    like a query result: fine to show the model after sanitizing, not fine to write to a log.

    `blocked` is set when a rule or a limit stopped the query, rather than a mistake in it. It is
    a label for the trace. Nothing is allowed or refused because of it.
    """

    blocked: BlockedBy | None = None


class QueryRejected(QueryError):
    """Postgres or this module refused the SQL. The model may be given one repair attempt."""

    def __init__(
        self, message: str, sqlstate: str | None = None, blocked: BlockedBy | None = None
    ) -> None:
        super().__init__(_cap_error(message))
        self.sqlstate = sqlstate  # None when this module refused it before Postgres saw it
        self.blocked = blocked


class QueryTimedOut(QueryError):
    """Cancelled for running too long. `source` says which timer did it, for the trace."""

    def __init__(self, source: Literal["client_timer", "server_timeout"]) -> None:
        super().__init__(f"query cancelled after the time limit ({source})")
        self.source = source
        self.blocked = "limit"


class QueryUnavailable(QueryError):
    """No usable connection: no free slot in time, no server, or a connection lost partway."""


class WrongRoleError(Exception):
    """A harness bug or a misconfigured pack, not a bad query. Never show this to the model."""


@dataclass(frozen=True)
class Column:
    name: str
    type_name: str  # the SQL type before the cast to text, so a caller can parse a value back


@dataclass(frozen=True)
class QueryResult:
    columns: tuple[Column, ...]
    rows: tuple[tuple[str | None, ...], ...]
    # True at exactly MAX_ROWS too: the limit cannot tell "exactly 501" from "more than 501".
    # That errs towards a false warning, never towards a false claim that the result is complete.
    row_limit_reached: bool
    byte_limit_reached: bool
    cut_values: tuple[tuple[int, int], ...]  # (row index, column index) of every shortened value

    @property
    def truncated(self) -> bool:
        return self.row_limit_reached or self.byte_limit_reached or bool(self.cut_values)


@dataclass(frozen=True)
class ReadLogin:
    """How to log in as a pack's read role. Each query logs in for itself: see _end_session."""

    settings: DbSettings
    read_role: str
    options: str = ""  # server settings for the session, for tests

    def connect(self) -> psycopg.Connection[TupleRow]:
        """The read role may hold two connections at once, so a third question waits its turn."""
        deadline = time.monotonic() + LOGIN_WAIT_SECONDS
        while True:
            try:
                return psycopg.connect(
                    host=self.settings.host,
                    port=self.settings.port,
                    dbname=self.settings.database,
                    user=self.read_role,
                    password=self.settings.password_for(self.read_role),
                    client_encoding="UTF8",  # _fetch_capped relies on this and checks it stays so
                    connect_timeout=int(LOGIN_WAIT_SECONDS),
                    options=self.options,
                )
            except psycopg.OperationalError as error:
                # The server gives no code to a login it refuses, so its words are all there is.
                if "too many connections" not in str(error):
                    raise QueryUnavailable("could not connect to the database") from None
                if time.monotonic() > deadline:
                    raise QueryUnavailable("timed out waiting for a database connection") from None
            time.sleep(0.05)


def run_generated_sql(
    login: ReadLogin, read_role: str, generated_sql: str, max_chars: int = MAX_SQL_CHARS
) -> QueryResult:
    """Run one query as `read_role`. Raises QueryError if there is no result. `max_chars` is only
    for SQL that no model wrote: see MAX_READING_CHARS."""
    if read_role in _NEVER_READ_ROLES:
        raise WrongRoleError(f"{read_role} is not a read role")
    statement = _clean_statement(generated_sql, max_chars)
    conn = login.connect()
    timer = _CancelTimer(conn)
    try:
        conn.autocommit = False
        conn.read_only = True  # psycopg now opens each transaction with BEGIN READ ONLY
        _check_session(conn, read_role)
        with timer:
            return _fetch_capped(conn, statement)
    except psycopg.Error as error:
        # Translated here, and re-raised without a chain, so the server's original error object
        # does not travel with the exception. Its text can be as large as a value the SQL built.
        # That memory has already been used by this point: libpq has no limit on error size (#36).
        translated = _translate(error, conn, timer, generated_sql)
    except UnicodeDecodeError:
        # The row arrived in the encoding the same row switched to, before the check could run.
        translated = QueryRejected("the query changed the client encoding", blocked="query")
    finally:
        _end_session(conn)
    raise translated from None


def _clean_statement(generated_sql: str, max_chars: int) -> bytes:
    """The bytes to wrap, or a rejection for text that must not reach libpq."""
    # libpq takes the query as a C string, so it stops at a NUL byte. The statement that reached
    # the server would be missing everything after it, including our closing parenthesis and
    # limit. Rejected here because nothing later would see it.
    if "\x00" in generated_sql:
        raise QueryRejected("the query contains a NUL character", blocked="query")
    if len(generated_sql) > max_chars:
        raise QueryRejected(f"the query is longer than {max_chars} characters", blocked="limit")
    # XPath that is grammar and not a function, so there is no grant to take away.
    # Like the XPath functions, it can ignore a cancel and hold one of the role's two connections.
    # A keyword can't be escaped or split, so looking for the letters finds every use. It also
    # refuses a store of that name, which is a fair price.
    if "xmltable" in generated_sql.lower():
        raise QueryRejected("the query uses XMLTABLE, which is not allowed", blocked="query")
    try:
        # Bytes also tell psycopg's types this is not a string built from a literal, which it
        # is not. With no parameters passed, psycopg does not look for % placeholders in it.
        return _strip_trailing_semicolons(generated_sql).encode("utf-8")
    except UnicodeEncodeError:
        raise QueryRejected("the query is not valid Unicode text") from None


_NAME_START = r"A-Za-z_\u0080-\U0010ffff"
_TOKEN = re.compile(
    rf"""
    (?P<space>[ \t\n\r\f\v]+)
    | (?P<line_comment>--[^\n\r]*)
    | (?P<block_comment>/\*)
    | (?P<semicolon>;)
    | [eE]'(?:[^'\\]|\\.|'')*'                                 # E'...' has backslash escapes
    | '(?:[^']|'')*'
    | "(?:[^"]|"")*"
    | \$(?P<tag>(?:[{_NAME_START}][{_NAME_START}0-9]*)?)\$.*?\$(?P=tag)\$   # $tag$...$tag$
    | (?P<word>[{_NAME_START}][{_NAME_START}0-9$]*)            # so a $ inside a name is no quote
    | .
    """,
    re.VERBOSE | re.DOTALL,
)


def _strip_trailing_semicolons(text: str) -> str:
    """Remove a final `;` and any spaces or comments after it. Otherwise return text unchanged.

    The model often ends SQL with `;`, sometimes followed by a comment, and `;` is a syntax error
    inside the wrap. Looking at the end of the string is not enough: `select ';'` and
    `select 1 -- done;` both end in something else, so this reads the text from the start.

    This is a convenience, not a control. If it misreads something, the server still sees the
    whole text inside the wrap, and decides.
    """
    statement_end = 0
    saw_semicolon = False
    for match in _tokens(text):
        if match.group("semicolon"):
            saw_semicolon = True
        else:
            statement_end = match.end()
            saw_semicolon = False
    return text[:statement_end] if saw_semicolon else text


def _tokens(text: str) -> Iterator[re.Match[str]]:
    """Every token but spaces and comments, in order."""
    position = 0
    while position < len(text):
        match = _TOKEN.match(text, position)
        assert match is not None  # the final `.` alternative matches any single character
        position = match.end()
        if match.group("block_comment"):
            position = _end_of_block_comment(text, position)
        elif not (match.group("space") or match.group("line_comment")):
            yield match


def _end_of_block_comment(text: str, position: int) -> int:
    """Postgres block comments nest, which a regular expression cannot follow."""
    depth = 1
    while depth > 0:
        opening = text.find("/*", position)
        closing = text.find("*/", position)
        if closing == -1:
            return len(text)  # unterminated: the server will reject it
        if opening != -1 and opening < closing:
            depth += 1
            position = opening + 2
        else:
            depth -= 1
            position = closing + 2
    return position


def _check_session(conn: psycopg.Connection[TupleRow], read_role: str) -> None:
    """Fail closed if this connection is not what the caller claims. Rule 3 in CLAUDE.md."""
    row = conn.execute(
        """
        select session_user, current_user, current_setting('transaction_read_only'),
               (select rolsuper or rolbypassrls or rolcreaterole or rolcreatedb or rolreplication
                from pg_catalog.pg_roles where rolname = session_user)
        """
    ).fetchone()
    assert row is not None  # a SELECT with no FROM always returns one row
    session_user, current_user, read_only, privileged = row
    if session_user != read_role or current_user != read_role:
        raise WrongRoleError(f"connection is {session_user}/{current_user}, wanted {read_role}")
    if read_only != "on":
        raise WrongRoleError("transaction is not read-only")
    if privileged:
        raise WrongRoleError(f"{read_role} has privileged role attributes")


def _fetch_capped(conn: psycopg.Connection[TupleRow], statement: bytes) -> QueryResult:
    # The newline before each closing parenthesis matters: without it a trailing `-- comment` in
    # the model's SQL would swallow the parenthesis and the limit.
    #
    # Step 1, the probe. prepare=True sends it through the extended protocol, where Postgres
    # refuses more than one command. A named cursor cannot take prepare=True (psycopg raises
    # TypeError), so this step is what rejects `select 1) as a; commit; select * from (select 2`.
    # limit 0 means the plan is built but no row is produced. Planning can still evaluate constant
    # expressions, which is why the timer is already running here.
    probe = b"select * from (" + statement + b"\n) as q limit 0"
    description = conn.execute(probe, prepare=True).description
    if not description:
        raise QueryRejected("the query returns no columns")
    columns = tuple(Column(item.name, _type_name(conn, item.type_code)) for item in description)

    # Step 2, the projection. left() runs on the server, so a huge value is cut before it reaches
    # our socket. Cutting it in Python would be too late: the whole value would already be in
    # memory. We ask for one more character than we keep, to know whether anything was cut.
    #
    # The column aliases are our own c1, c2, ...: the model's names never enter this text, and
    # they solve duplicate names (`select 1, 1`), which `select q.name` could not address.
    # pg_catalog is explicit so that a changed search_path cannot select some other left().
    aliases = [f"c{index}" for index in range(1, len(columns) + 1)]
    selected = ", ".join(
        f"pg_catalog.left({alias}::pg_catalog.text, {MAX_VALUE_CHARS + 1})" for alias in aliases
    )
    capped = (
        f"select {selected} from (".encode()
        + statement
        + f"\n) as q({', '.join(aliases)}) limit {MAX_ROWS}".encode()
    )

    rows: list[tuple[str | None, ...]] = []
    cut_values: list[tuple[int, int]] = []
    budget = MAX_RESULT_BYTES - sum(len(column.name.encode()) for column in columns)
    byte_limit_reached = False

    # A named cursor keeps the result on the server. psycopg's default cursor downloads all of it
    # during execute(), before any fetch could stop it.
    with conn.cursor(name=CURSOR_NAME) as cursor:
        cursor.execute(capped)
        # One row at a time, because a row can be large: up to 1,664 columns of 1,001 characters.
        # Fetching in batches could overshoot the budget by megabytes before we could look.
        while (fetched := cursor.fetchone()) is not None:
            # A query can call set_config('client_encoding', ...). Text decoded under another
            # encoding would be silently wrong, or arrive as bytes.
            if conn.info.encoding != "utf-8":
                raise QueryRejected("the query changed the client encoding", blocked="query")
            row: list[str | None] = []
            row_bytes = 1  # so a row of nothing but NULLs still uses up the budget
            for column_index, value in enumerate(fetched):
                if value is not None and len(value) > MAX_VALUE_CHARS:
                    value = value[:MAX_VALUE_CHARS]
                    cut_values.append((len(rows), column_index))
                row.append(value)
                row_bytes += 1 if value is None else len(value.encode()) + 1
            if row_bytes > budget:
                byte_limit_reached = True
                # This row is not returned, so it must not stay marked as cut.
                cut_values = [cell for cell in cut_values if cell[0] != len(rows)]
                break
            budget -= row_bytes
            rows.append(tuple(row))

    return QueryResult(
        columns=columns,
        rows=tuple(rows),
        row_limit_reached=len(rows) >= MAX_ROWS,
        byte_limit_reached=byte_limit_reached,
        cut_values=tuple(cut_values),
    )


def _type_name(conn: psycopg.Connection[TupleRow], oid: int) -> str:
    info = conn.adapters.types.get(oid)
    return info.name if info is not None else "unknown"


class _CancelTimer:
    """Stops the running query from outside at TIMEOUT_SECONDS. Used as a context manager.

    It does not depend on any server setting, so generated SQL cannot turn it off. A context
    manager (a `with` block, like try/finally around a resource) guarantees this thread has
    stopped before the block ends. A cancel it already sent can still arrive late, which is why a
    connection is closed, not reused, once the timer has fired.

    A cancel is only a request, and some functions do not check for it while they run (xpath is
    one). So if the query is still going after a short grace period, the timer shuts the socket,
    and the waiting call fails at once. The server may keep working on that query until it next
    tries to talk to us, holding its connection slot until then (#36).
    """

    def __init__(self, conn: psycopg.Connection[TupleRow]) -> None:
        self._conn = conn
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, name="redoubt-sql-timer", daemon=True)
        self._socket: socket.socket | None = None
        self.fired = False

    def __enter__(self) -> Self:
        # Our own duplicate of the socket, taken now. If libpq closes its copy, the number could be
        # reused by something else, and shutting that down later would hit the wrong connection.
        self._socket = socket.socket(fileno=os.dup(self._conn.fileno()))
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._done.set()
        self._thread.join()
        if self._socket is not None:
            self._socket.close()

    def _run(self) -> None:
        # Event.wait returns True if the query finished first, False if the time ran out.
        if self._done.wait(TIMEOUT_SECONDS):
            return
        self.fired = True
        # A cancel landing in the gap between two FETCHes is ignored. That is safe: the hard stop
        # below follows anyway.
        with contextlib.suppress(psycopg.Error):
            self._conn.cancel_safe(timeout=HARD_STOP_GRACE_SECONDS)
        if self._done.wait(HARD_STOP_GRACE_SECONDS):
            return
        assert self._socket is not None  # set in __enter__, before this thread starts
        with contextlib.suppress(OSError):
            self._socket.shutdown(socket.SHUT_RDWR)


# Commands that are not questions. As the first word, they mean the SQL tried to do something else.
_COMMAND_NAMES = """
insert update delete merge truncate copy create alter drop grant revoke set reset do call explain
begin start commit end rollback abort savepoint release prepare execute deallocate declare
lock listen notify unlisten load vacuum analyze cluster reindex refresh comment security
reassign import discard checkpoint
"""
_COMMANDS = frozenset(_COMMAND_NAMES.split())
_STATEMENTS = _COMMANDS | {"select", "with", "values", "table"}
_WRITES = frozenset({("insert", "into"), ("delete", "from"), ("merge", "into")})

_NOT_ALLOWED = frozenset(
    {
        errors.InsufficientPrivilege.sqlstate,
        errors.ReadOnlySqlTransaction.sqlstate,
        errors.ActiveSqlTransaction.sqlstate,  # turning read-only off from inside
        errors.CantChangeRuntimeParam.sqlstate,
    }
)
_LIMITS = frozenset(
    {errors.ConfigurationLimitExceeded.sqlstate, errors.ProgramLimitExceeded.sqlstate}
)
_UNCLEAR = frozenset({errors.SyntaxError.sqlstate, errors.FeatureNotSupported.sqlstate})


def _why_blocked(sqlstate: str | None, message: str, generated_sql: str) -> BlockedBy | None:
    """Was this SQL stopped by a rule or a limit, or is it only wrong?

    Most refusals have an error code of their own. But inside the wrap, `delete from x` and
    `select 1; select 2` are plain syntax errors, the same as a typo, so for those we look at what
    the SQL tried to do. This can mislabel odd SQL. It can't let any through.
    """
    if sqlstate in _NOT_ALLOWED:
        return "query"
    if sqlstate in _LIMITS:
        return "limit"
    if sqlstate not in _UNCLEAR:
        return None
    if "INTO is not allowed" in message or "is not allowed in a non-volatile" in message:
        return "query"
    # Words in lower case. Anything else, such as a string, is only its first character, so what
    # is written inside it is not mistaken for SQL.
    parts = [
        m.group().lower() if m.group("word") else m.group()[:1] for m in _tokens(generated_sql)
    ]
    pairs = set(pairwise(parts))
    if (parts and parts[0] in _COMMANDS) or pairs & _WRITES:
        return "query"
    if any(first == ";" and second in _STATEMENTS for first, second in pairs):
        return "query"
    if "update" in parts and "set" in parts[parts.index("update") :]:
        return "query"
    return None


def _translate(
    error: psycopg.Error,
    conn: psycopg.Connection[TupleRow],
    timer: _CancelTimer,
    generated_sql: str,
) -> QueryError:
    if timer.fired:
        return QueryTimedOut("client_timer")
    if isinstance(error, errors.QueryCanceled):
        return QueryTimedOut("server_timeout")
    if conn.broken or conn.closed:
        return QueryUnavailable("the database connection was lost")
    message = error.diag.message_primary or str(error)
    blocked = _why_blocked(error.sqlstate, message, generated_sql)
    return QueryRejected(message, error.sqlstate, blocked)


def _cap_error(message: str) -> str:
    # A server error can quote a value the SQL built, such as a 100 MB string cast to integer.
    if len(message) <= MAX_ERROR_CHARS:
        return message
    return message[:MAX_ERROR_CHARS] + " [truncated]"


def _end_session(conn: psycopg.Connection[TupleRow]) -> None:
    """ROLLBACK, then close. Never raises for the database.

    Closed rather than cleaned, because Postgres has no command that cleans everything. After
    ROLLBACK and DISCARD ALL, a later query could still see the random seed an earlier one set,
    and the names of settings it made up. Names can spell out text, so one member's private note
    could have reached another member's run that way (#38). A new login costs a few milliseconds.
    """
    try:
        conn.rollback()
    except psycopg.Error:
        pass  # closing ends the transaction too, and never commits it
    finally:
        conn.close()
