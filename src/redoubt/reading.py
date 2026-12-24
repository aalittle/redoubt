"""Reading a question before answering it: the harness side.

A pack may give an agent a reader. The reader turns a question into a reading: named fields
(what the question is about, the period, the kind of answer, qualifiers), each with where its
value came from. When the reading is complete, the reader also returns the SQL built from it, and
only from it, so the reading the person sees is exactly what ran. When it is not complete, the
reader says which parts are missing and the harness declines rather than guess.

The person can correct any field and ask again. Corrections are checked by the pack against its
own data, and a correction it can't check is refused, not guessed.

The harness knows nothing about what the fields mean: names, values and SQL all come from the
pack (rule 1 in CLAUDE.md). See docs/adr/0012-show-the-reading.md.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from redoubt.tools import ToolResult

# Where a field's value came from. "default" matters most: the person should know the reader
# assumed it, because nothing in the question said so. "fixed" is a screen's own question: nobody
# typed it, so nothing was read or assumed.
Source = Literal["question", "default", "correction", "fixed"]


class CorrectionError(ValueError):
    """A correction the pack can't check against its data. The run stops; nothing is guessed."""


class ReadingUnavailable(Exception):
    """The pack could not get the data it reads questions with, such as when the database is down.
    Not a declined reading: the question was never looked at properly, so nothing about it may be
    shown. The message is shown to the person."""


@dataclass(frozen=True)
class ReadingField:
    name: str
    value: str  # as the person sees it; every field is shown, empty ones included
    source: Source


@dataclass(frozen=True)
class Reading:
    fields: tuple[ReadingField, ...]
    sql: str | None  # built from the fields alone; None when the reading is not complete
    missing: tuple[str, ...] = ()  # why there is no SQL, in plain words

    def __post_init__(self) -> None:
        # A reading with SQL and reasons not to run it would be ambiguous. Refuse to build one.
        if (self.sql is None) == (not self.missing):
            raise ValueError("a reading has SQL or reasons it is missing, never both or neither")


class Reader(Protocol):
    """What a pack supplies. `run` executes SQL as the pack's read role, through query isolation
    (rule 3 in CLAUDE.md), and is the only way the harness runs a reading's SQL."""

    def fields(self) -> Mapping[str, str]:
        """Each field a person can correct, with a short help text for its values."""
        ...

    def read(self, question: str, corrections: Mapping[str, str]) -> Reading:
        """Raises CorrectionError for a correction it can't check, and ReadingUnavailable when
        the pack's own data can't be read."""
        ...

    def run(self, sql: str) -> ToolResult:
        """Raises redoubt.tools.ToolError when the query fails."""
        ...


def parse_corrections(pairs: Sequence[str], known: Mapping[str, str]) -> dict[str, str]:
    """`["kind=total", "status=posted"]` -> a dict. Unknown names and repeats are refused: a typo
    must not be silently ignored, or the person would think they had corrected something."""
    corrections: dict[str, str] = {}
    for pair in pairs:
        name, sep, value = pair.partition("=")
        name = name.strip()
        if not sep:
            raise CorrectionError(f"'{pair}' is not field=value")
        if name not in known:
            raise CorrectionError(f"no field '{name}'; fields are: {', '.join(known)}")
        if name in corrections:
            raise CorrectionError(f"field '{name}' is corrected twice")
        corrections[name] = value.strip()
    return corrections
