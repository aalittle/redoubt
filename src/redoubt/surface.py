"""What a pack may add to the web UI, in shapes the harness can show without knowing the domain.

The harness must not learn what a category is (rule 1 in CLAUDE.md). So a pack offers a queue of
items that each need a choice, simple forms that turn into proposals, and a file importer. The
server calls them and the browser draws them, all from these shapes.

Everything here is text and choices. Nothing a pack returns is treated as HTML.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow

from redoubt.approvals import Outcome
from redoubt.members import Member

Connection = psycopg.Connection[TupleRow]


class SurfaceError(Exception):
    """The person asked for something that can't be done. The message is shown to them."""


@dataclass(frozen=True)
class QueueItem:
    id: str
    group: str  # items with the same group are shown and decided together, under this name
    label: str  # the item's own text, always shown, so that a wrong group can be seen
    detail: str
    current: str | None  # the choice stored now, sent back with a decision so a change is noticed
    suggested: str | None  # None: nothing suggests a choice, so the person has to
    source: str
    confidence: float | None


@dataclass(frozen=True)
class QueueChoice:
    """One decision, carrying exactly what the person saw."""

    id: str
    current: str | None
    choice: str


@dataclass(frozen=True)
class QueueView:
    items: Sequence[QueueItem]
    choices: Sequence[str]


class ReviewQueue(Protocol):
    @property
    def title(self) -> str: ...

    def view(self, conn: Connection) -> QueueView: ...

    def refresh(self, conn: Connection, member: Member, trace_root: Path) -> str:
        """Look for new suggestions. Changes no household data. Returns what happened."""
        ...

    def decide(
        self, conn: Connection, member: Member, trace_root: Path, choices: Sequence[QueueChoice]
    ) -> Outcome:
        """Apply all of these choices as one approved proposal, or none of them."""
        ...

    def correct(
        self, conn: Connection, member: Member, trace_root: Path, choices: Sequence[QueueChoice]
    ) -> tuple[Outcome, UUID | None]:
        """Apply one choice made by hand to all of these, or to none. May also propose something for
        next time: its id."""
        ...

    def reject(self, conn: Connection, member: Member, trace_root: Path, ids: Sequence[str]) -> int:
        """Drop suggestions, so that they are not made again. Returns how many."""
        ...


@dataclass(frozen=True)
class FormField:
    name: str
    label: str
    help: str = ""
    options: tuple[str, ...] = ()  # empty: free text
    default: str = ""
    required: bool = True


@dataclass(frozen=True)
class Draft:
    """A proposal a form asks for. The server creates it; a form never writes."""

    kind: str
    payload: Mapping[str, Any]
    affected_rows: int | None = None
    # A waiting proposal that this one takes the place of. It is closed once this one is stored.
    replaces: UUID | None = None


class Form(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def title(self) -> str: ...
    def fields(self, conn: Connection) -> Sequence[FormField]:
        """What to fill in. None means there is nothing to do with this form now."""
        ...

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft: ...


class FileImporter(Protocol):
    @property
    def title(self) -> str: ...
    def fields(self, conn: Connection) -> Sequence[FormField]: ...
    def run(
        self,
        conn: Connection,
        member: Member | None,
        trace_root: Path,
        data: bytes,
        values: Mapping[str, str],
    ) -> Sequence[str]:
        """Import one file, trace it, and return a summary as lines. `member` is None only for the
        very first import, which creates the household, and must fail if one exists by then.
        Raises SurfaceError if it refuses the file."""
        ...


@dataclass(frozen=True)
class PackSurface:
    queue: ReviewQueue | None = None
    forms: Sequence[Form] = ()
    importer: FileImporter | None = None
