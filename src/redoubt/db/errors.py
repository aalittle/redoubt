"""Database errors, in our own words, and in the trace of whatever they interrupted."""

from collections.abc import Generator
from contextlib import contextmanager, suppress

import psycopg

from redoubt.trace import ErrorEvent, TraceError, TraceWriter

LOST = "the database connection was lost"
LOST_WHILE_SAVING = f"{LOST}, so this may or may not have been saved"

_TRACED = "this is in the trace"


def is_traced(error: BaseException) -> bool:
    """Already recorded where it happened? Then whoever catches it next need not do it again."""
    return _TRACED in getattr(error, "__notes__", ())


def is_lost(error: psycopg.Error) -> bool:
    """Did the connection go, rather than the database answering with an error? 57P is Postgres
    ending the connection itself, such as at a shutdown."""
    if not isinstance(error, psycopg.OperationalError):
        return False
    return error.sqlstate is None or error.sqlstate.startswith("57P")


def describe(error: psycopg.Error) -> str:
    """A fixed sentence. The database's own words can quote the data it was working on."""
    if is_lost(error):
        return LOST
    return f"the database could not finish: {error.sqlstate or type(error).__name__}"


@contextmanager
def database_errors_traced(trace: TraceWriter, where: str) -> Generator[None]:
    """Put a database error in this trace, then let it carry on to the caller. For work that
    saves something: if the connection went during the commit, nobody knows if it was saved.
    Without this the trace would be empty or stop partway, and /api/promises could not use it."""
    try:
        yield
    except psycopg.Error as error:
        message = LOST_WHILE_SAVING if is_lost(error) else describe(error)
        # If the trace can't be written either, the database error still has to come out. A
        # TraceError would tell the person that nothing was done, and here nobody knows.
        with suppress(TraceError):
            trace.emit(ErrorEvent, where=where, message=message, recoverable=True)
            error.add_note(_TRACED)
        raise
