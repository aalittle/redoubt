"""The database connection of a terminal command. If it fails, the person gets one clear line, and
a trace file gets an `error`: a command has no server's log to write to (PRD NFR 8)."""

from collections.abc import Generator, Sequence
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.rows import TupleRow

from redoubt.db.audit import AuditError, audit_database
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.errors import LOST, LOST_WHILE_SAVING, describe, is_lost, is_traced
from redoubt.db.packs import PackDb
from redoubt.db.settings import load_settings
from redoubt.trace import ErrorEvent, TraceError, TraceWriter, trace_path

NO_CONNECTION = "could not connect to the database"
START_IT = "If it isn't running, start it with `docker compose up -d`."


class DatabaseUnavailable(psycopg.OperationalError):
    """In our words. Still a psycopg error, so whatever handles those handles this."""


@contextmanager
def command_connection(
    command: str, root: Path, *, autocommit: bool = True, saves: bool = True
) -> Generator[psycopg.Connection[TupleRow]]:
    """Connect as the app role for `redoubt <command>`. `saves` is False for one that only reads:
    then there is no doubt about what was saved."""
    settings = load_settings()
    try:
        conn = settings.connect(APP_ROLE, autocommit=autocommit)
    except psycopg.OperationalError as error:
        record_failure(root, command, NO_CONNECTION)
        # The driver's own reason is for the person only. It tells a stopped database from a
        # wrong password, and it names the host and role, which the trace has no need for.
        why = " ".join(str(error).split())  # it can have several lines
        raise DatabaseUnavailable(f"{NO_CONNECTION}: {why}. {START_IT}") from error
    try:
        with conn:
            yield conn
    except psycopg.Error as error:
        lost = LOST_WHILE_SAVING if saves else LOST
        if not is_traced(error):
            record_failure(root, command, lost if is_lost(error) else describe(error))
        if is_lost(error):
            raise DatabaseUnavailable(f"{lost}. Check before you try again.") from error
        raise


def record_failure(root: Path, command: str, message: str) -> None:
    """An `error` in a trace file of its own."""
    trace_id = uuid4()
    # The person must hear about the database even when the trace can't be written.
    with (
        suppress(TraceError),
        TraceWriter(trace_path(root, trace_id, datetime.now(UTC).date()), trace_id) as trace,
    ):
        trace.emit(ErrorEvent, where=f"redoubt {command}", message=message, recoverable=True)


SHOWN = 5  # an update can cause fifty, all with one cause. The trace has them all.
SET_IT_UP = "After an update, run `uv run redoubt db setup`. If this stays, check each line."


def require_sound_database(command: str, root: Path, packs: Sequence[PackDb]) -> None:
    """Raise AuditError, and trace it, if a grant, role or policy is not as Redoubt leaves it.

    Setup checks this too, but a role can change its own settings, and a person can change a
    grant, at any time after. So the commands that run a model's SQL look again first (#40).
    """
    try:
        audit_database(load_settings(), packs)
    except AuditError as error:
        message = f"the database is not as Redoubt set it up: {'; '.join(error.problems)}"
        record_failure(root, command, message)
        shown, more = error.problems[:SHOWN], len(error.problems) - SHOWN
        raise AuditError(
            [*shown, *([f"and {more} more"] if more > 0 else []), SET_IT_UP]
        ) from error
    except psycopg.Error as error:  # such as a wrong password for a role only this check uses
        record_failure(root, command, f"could not check the database: {describe(error)}")
        why = " ".join(str(error).split())  # for the person only, as in command_connection
        raise AuditError([f"it could not be checked: {why}", SET_IT_UP]) from error
