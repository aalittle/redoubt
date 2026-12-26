"""What a pack may add to the web UI, in shapes the harness can show without knowing the domain.

The harness must not learn what a category is (rule 1 in CLAUDE.md). So a pack offers a queue of
items that each need a choice, simple forms that turn into proposals, a file importer, and screens
of figures. The server calls them and the browser draws them, all from these shapes. The words for
what the data is about come from the pack too (`Wording`). See ADR 0028.

Everything here is text, numbers and choices. Nothing a pack returns is treated as HTML.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow

from redoubt.approvals import How, Outcome
from redoubt.members import Member
from redoubt.providers.base import ModelProvider
from redoubt.reading import Reading
from redoubt.tools import ToolResult

if TYPE_CHECKING:  # agents.py imports this module
    from redoubt.agents import PackSpec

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
    guess: bool = False  # a model suggested it, so the page must not show it as known
    unseen: bool = False  # nothing written this way was ever decided, so the page must show it


@dataclass(frozen=True)
class QueueChoice:
    """One decision, carrying exactly what the person saw."""

    id: str
    current: str | None
    choice: str


@dataclass(frozen=True)
class SignedChoices:
    """The choice for one group, as a part of a signature."""

    how: How
    choices: Sequence[QueueChoice]
    values: Mapping[str, str] | None = None  # what goes with it for next time, as it was shown


@dataclass(frozen=True)
class LastSigned:
    """The newest signature that still stands, for the button that takes it back."""

    id: UUID
    at: datetime
    by: str
    changes: int


@dataclass(frozen=True)
class Leading:
    """A group worth settling before the others, and what it is worth, in the pack's words."""

    group: str
    note: str


@dataclass(frozen=True)
class Section:
    """A heading in a long list of options, and the options under it."""

    label: str
    options: Sequence[str]


@dataclass(frozen=True)
class QueueView:
    items: Sequence[QueueItem]
    choices: Sequence[str]
    first: Sequence[Leading] = ()  # most worth settling first; the page keeps this order
    sections: Sequence[Section] = ()  # `choices` again, each one once; empty for a plain list


@dataclass(frozen=True)
class NextTime:
    """A second change that goes with a choice, so that the next one like it needs none, such as a
    rule. The person sees all of it before deciding, and both are then one approval."""

    label: str
    lines: Sequence[tuple[str, str]]  # exactly what it is, and what it reaches today
    values: Mapping[str, str]  # sent back with the decision, so that only what was shown is done


@dataclass(frozen=True)
class Guesses:
    """What one short round of asking the local model came to. The page asks for the next one."""

    suggested: int  # items that now have a suggestion
    unsure: int  # groups the model had no usable answer for
    asked: Sequence[str]  # the groups of this round; the page sends all of them back
    left: int  # groups nobody has asked about yet
    failed: str | None = None  # why there was no answer at all


class ReviewQueue(Protocol):
    @property
    def title(self) -> str: ...

    def view(self, conn: Connection) -> QueueView: ...

    def refresh(self, conn: Connection, member: Member, trace_root: Path) -> str:
        """Look for new suggestions without a model. Changes no household data. Returns what
        happened."""
        ...

    def guess(
        self,
        conn: Connection,
        member: Member,
        trace_root: Path,
        pack: "PackSpec",
        provider: ModelProvider,
        master_key: bytes,
        asked: Sequence[str],
    ) -> Guesses:
        """Ask the local model about a few groups that have no suggestion yet, and none of those
        in `asked`. Each answer is only a suggestion, and is saved before this returns."""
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
        next time, for whoever was not shown it: its id."""
        ...

    def next_time(self, conn: Connection, choices: Sequence[QueueChoice]) -> NextTime | None:
        """What could go with this choice, or None. Reads only."""
        ...

    def decide_for_next_time(
        self,
        conn: Connection,
        member: Member,
        trace_root: Path,
        choices: Sequence[QueueChoice],
        values: Mapping[str, str],
    ) -> Outcome:
        """Apply the choice and what goes with it as one approved proposal, or neither. Raises
        SurfaceError if what goes with it is not what `values` says any more."""
        ...

    def sign(
        self,
        conn: Connection,
        member: Member,
        trace_root: Path,
        signature: UUID,
        signed: Sequence[SignedChoices],
        changes: int,
    ) -> Outcome:
        """Apply all of these as one approved proposal with this id, or none of them. `changes` is
        the number on the button. Another number is refused, and so is a guess that is said to have
        been decided before."""
        ...

    def last_signed(self, conn: Connection) -> LastSigned | None: ...

    def take_back(
        self, conn: Connection, member: Member, trace_root: Path, signature: UUID, changes: int
    ) -> Outcome:
        """Return everything one signature changed to what it was, as an approval of its own. If
        one of those rows has changed since, nothing is returned."""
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
    sections: Sequence[Section] = ()  # `options` again, each one once; empty for a plain list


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


@dataclass(frozen=True)
class StartingGroup:
    name: str
    holds: str = ""  # what would be in it, in the pack's words


@dataclass(frozen=True)
class StartingGroups:
    """A first list to change and save. `list` says which one it is, and comes back with it."""

    list: str
    intro: str
    groups: Sequence[StartingGroup]
    notes: Sequence[str] = ()
    suggested: bool = False  # made from this person's own data by the local model


class Starting(Protocol):
    """The first list of groups that a new person sorts their data into."""

    @property
    def title(self) -> str: ...
    @property
    def form(self) -> str:
        """The form that takes what the person made of the list. The page approves its proposal at
        once, because pressing Save on a list they can see is the approval."""
        ...

    def view(self, conn: Connection) -> StartingGroups | None:
        """The list to show now. None when they have groups already, or nothing to put in one."""
        ...

    def suggest(
        self,
        conn: Connection,
        member: Member,
        trace_root: Path,
        pack: "PackSpec",
        provider: ModelProvider,
        master_key: bytes,
        watch: Callable[[int, int], bool],
    ) -> str:
        """Ask the local model for a list, which `view` then gives. `watch` is told how many were
        asked about, of how many, and answers False to stop. Returns what the person should know,
        or nothing. Raises SurfaceError if it can't."""
        ...


@dataclass(frozen=True)
class FileQuestion:
    """What an importer must be told before it can read a file. Nothing has been saved.

    The page shows the row and the fields, sends the answers back with the same file, and offers
    the import only once `reads` says what the answers come to and there is no `problem`."""

    title: str
    intro: str
    row: Sequence[tuple[str, str]]  # one row of the file: what each part is called, and holds
    fields: Sequence[FormField]
    reads: Sequence[str] = ()  # rows of the file in words, read with these answers
    note: str = ""
    problem: str = ""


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
        sure: bool = False,
    ) -> Sequence[str] | FileQuestion:
        """Import one file, trace it, and return a summary as lines. Or save nothing and return a
        question, whose answers come back in `values`. `sure` means that the person has seen what
        their answers come to; without it, answers alone never import. `member` is None only for the
        very first import, which creates the household, and must fail if one exists by then.
        Raises SurfaceError if it refuses the file."""
        ...


# --- a screen of figures ---


@dataclass(frozen=True)
class RowAction:
    """A change a person may ask for on one row. The pack's form proposes it, from `values` and the
    row's own `column`, which the page sends back and does not show."""

    label: str  # what the button says
    form: str
    column: str
    values: Mapping[str, str]


@dataclass(frozen=True)
class Question:
    """One of the fixed questions a screen asks. The pack states the whole reading, so there is no
    text to misread. `id` names it in the trace and ties what is drawn to it."""

    id: str
    label: str
    reading: Reading
    rows_sql: str | None = None  # finds the rows behind the answer, for the person to check
    action: RowAction | None = None  # on each of those rows


@dataclass(frozen=True)
class Figure:
    """One number, as the person reads it."""

    label: str
    value: str
    question: str  # the id of the question it came from: every number has one
    note: str = ""


@dataclass(frozen=True)
class Point:
    label: str
    size: Decimal  # how far along the scale it is drawn
    value: str  # the same, as the person reads it
    unfinished: bool = False  # still being added to, so not comparable with the others


@dataclass(frozen=True)
class Series:
    """The same thing over time, in order."""

    label: str
    points: Sequence[Point]
    question: str
    note: str = ""


@dataclass(frozen=True)
class Row:
    label: str
    size: Decimal  # the low end, when it is a range
    value: str  # the same, as the person reads it, with both ends when it is a range
    high: Decimal | None = None  # the most it could be, while that isn't settled
    question: str | None = None  # when this row has rows of its own to open
    details: Sequence[str] = ()  # what there is to know about it, a sentence each
    pick: str | None = None  # or a closer look at it, which `Picks` gives


@dataclass(frozen=True)
class Listing:
    """Parts beside each other, largest first or in whatever order the pack gives."""

    label: str
    rows: Sequence[Row]
    question: str
    note: str = ""


@dataclass(frozen=True)
class Line:
    """One thing over time, small. `note` is for a change the pack has tested, and is empty when
    there is nothing to say: the page adds no words of its own about a line's shape."""

    label: str
    points: Sequence[Point]
    question: str
    note: str = ""


@dataclass(frozen=True)
class Lines:
    """Several lines under each other, each on its own scale."""

    label: str
    lines: Sequence[Line]
    note: str = ""


@dataclass(frozen=True)
class Span:
    low: Decimal
    high: Decimal


@dataclass(frozen=True)
class BuildupNames:
    """What the pack calls each part of the drawing. They finish a sentence, so no capitals but a
    name's own."""

    so_far: str
    usual: str
    spread: str
    ends: str


@dataclass(frozen=True)
class Buildup:
    """One total growing step by step, beside how earlier ones grew, and where it could end. All of
    it is on one scale, so the shapes can be compared."""

    label: str
    so_far: Sequence[Point]  # one for each step there has been
    usual: Sequence[Point]  # one for each step there will be
    spread: Sequence[Span]  # the lowest and highest of the earlier ones, at each of those steps
    ends: Sequence[Point]  # where it could end: the low end and the high end, or nothing
    marks: Sequence[Point]  # the lines of the scale, lowest first. The last is the top
    names: BuildupNames
    question: str
    note: str = ""


@dataclass(frozen=True)
class QueueLink:
    """A way to the review queue, with why it matters here. The first `show` of its leading groups
    can be settled on the screen itself. With none left to show, the page leaves the link out."""

    label: str
    note: str = ""
    show: int = 0


@dataclass(frozen=True)
class Slider:
    """One amount that a person can move, to see what it would come to. It starts at `start`."""

    label: str
    start: Point
    top: Decimal  # the far end. The near end is 0
    step: Decimal
    past: Sequence[Point]  # what it really was each time before, oldest first
    question: str


@dataclass(frozen=True)
class SliderNames:
    """The pack's words around the amounts. The page adds the numbers, and says nothing about
    whether a change is a good one."""

    unit: str  # stands before each amount
    each: str  # after an amount: how often there is one
    all: str  # after a sum: the time it covers
    past: str  # what `past` counts


@dataclass(frozen=True)
class Sliders:
    """What it would come to if some amounts were different. The page works it out: the change,
    `times` over. Nothing is sent or kept."""

    label: str
    sliders: Sequence[Slider]
    times: int
    names: SliderNames
    note: str = ""


@dataclass(frozen=True)
class Notice:
    """One thing worth a second look, and one way to settle it. Settling it is a change like any
    other, so it names the pack's form that proposes it, and what to put in it."""

    label: str
    detail: str
    question: str
    action: str  # what the button says
    form: str
    values: Mapping[str, str]


@dataclass(frozen=True)
class Notices:
    label: str
    items: Sequence[Notice]
    note: str = ""


@dataclass(frozen=True)
class Answer:
    label: str  # what the button says
    values: Mapping[str, str]  # what goes into the form


@dataclass(frozen=True)
class Asking:
    """Something only the person knows, with every answer there is. Pressing one is the approval:
    the page has the pack's form propose that change, and approves it at once. So `detail` and the
    answers must say all that it does."""

    label: str  # the question
    detail: Sequence[str]  # what it is about, a sentence each
    question: str  # finds the rows it is about
    form: str
    answers: Sequence[Answer]
    note: str = ""


@dataclass(frozen=True)
class Difference:
    """One part of why two amounts differ."""

    label: str
    size: Decimal  # how long its bar is: never below 0, so the block says which way it went
    value: str  # the same, as the person reads it
    question: str
    details: Sequence[str] = ()  # what it was made of, a sentence each


@dataclass(frozen=True)
class Differences:
    """What made one amount differ from another, all in one direction. The parts that went the
    other way are a block of their own, so that no bar has to be read as a minus."""

    label: str
    items: Sequence[Difference]
    top: Decimal  # the length of a full bar, the same in blocks that are read together
    question: str  # what the amounts and the details were worked out from
    note: str = ""


@dataclass(frozen=True)
class Option:
    pick: str  # sent back when it is chosen
    label: str
    under: str = ""  # a heading for it and those after it, in a long list


@dataclass(frozen=True)
class Choice:
    """Things to take a closer look at, one at a time. Choosing one opens the screen that the pack
    gives for it (`Picks`), under this block. Nothing is asked about any of them before that."""

    label: str
    prompt: str  # names the list
    options: Sequence[Option]  # the first one is chosen to begin with
    action: str  # what the button says
    note: str = ""


@dataclass(frozen=True)
class Fact:
    """Words in a sentence that were worked out, and the question they came from. A number, a date
    or a name from the data is always one of these."""

    text: str
    question: str
    pick: str | None = None  # pressing it opens this closer look, which `Picks` gives
    rows: bool = False  # or the rows behind the question. With neither, it can't be pressed


@dataclass(frozen=True)
class Way:
    """A button under a paragraph, that asks for a change to settle what it says. It names the
    pack's form that proposes it, and what to put in it."""

    label: str
    form: str
    values: Mapping[str, str]


@dataclass(frozen=True)
class Paragraph:
    """Sentences, for a page that is read and not scanned. Plain text holds the pack's own words
    and no digit, so that no number on the page lacks a question (see `screen_json`)."""

    said: Sequence[str | Fact]
    start: str = ""  # the first words, which stand out
    title: bool = False  # the one the page opens with
    ways: Sequence[Way] = ()  # only an owner sees them


@dataclass(frozen=True)
class Word:
    """One place in a sentence, filled from a list. With no options it is not shown, and `chosen` is
    still sent back."""

    name: str  # what the list is, for someone who hears the page
    before: str  # the plain words in front of it
    options: Sequence[Option]
    chosen: str  # the `pick` of one of its options


@dataclass(frozen=True)
class Sentence:
    """A question whose words are lists. The page joins the chosen words with a full stop, and that
    is the `pick` of the screen that answers it (`Picks`). So there is no text to misread."""

    words: Sequence[Word]
    end: str = "?"

    def __post_init__(self) -> None:
        picks = [word.chosen for word in self.words]
        picks += [option.pick for word in self.words for option in word.options]
        if any("." in pick for pick in picks):
            raise ValueError("a word of a sentence has a full stop in what is sent back")
        for word in self.words:
            if word.options and word.chosen not in {option.pick for option in word.options}:
                raise ValueError(f"the word chosen for {word.name!r} is not in its list")


Block = (
    Figure
    | Series
    | Listing
    | Lines
    | Buildup
    | Sliders
    | Notices
    | Asking
    | Differences
    | Choice
    | QueueLink
    | Paragraph
    | Sentence
)
BLOCK_NAMES: dict[type[Any], str] = {
    Figure: "figure",
    Series: "series",
    Listing: "listing",
    Lines: "lines",
    Buildup: "buildup",
    Sliders: "sliders",
    Notices: "notices",
    Asking: "asking",
    Differences: "differences",
    Choice: "choice",
    QueueLink: "queue_link",
    Paragraph: "paragraph",
    Sentence: "sentence",
}


@dataclass(frozen=True)
class ScreenView:
    headline: str
    summary: str
    blocks: Sequence[Block]
    limits: Sequence[str] = ()  # what the figures leave out, always shown
    # Questions known only once the others were answered, such as one for each line of a list. They
    # are not run when the screen opens: only their rows can be asked for, through `Finds`.
    behind: Sequence[Question] = ()


# A question's result, or None if it could not be answered. None is never drawn as a zero.
Answers = Mapping[str, ToolResult | None]


class Screen(Protocol):
    """Figures from fixed questions. The harness runs the questions, as the pack's read role, and
    the pack turns the answers into words and blocks."""

    @property
    def name(self) -> str: ...
    @property
    def title(self) -> str: ...
    def questions(self) -> Sequence[Question]:
        """Raises ReadingUnavailable when the pack's own data can't be read."""
        ...

    def run(self, sql: str) -> ToolResult:
        """Run one question's SQL, as `Reader.run` does: as the pack's read role, through query
        isolation. Raises redoubt.tools.ToolError when the query fails."""
        ...

    def rows(self, sql: str) -> ToolResult:
        """The same for `rows_sql`, with more rows than an answer has."""
        ...

    def draw(self, answers: Answers) -> ScreenView: ...


@runtime_checkable
class Picks(Protocol):
    """A screen with something on it to look at more closely: a `Choice`, or a `Fact` or `Row` with
    a `pick`."""

    def picked(self, pick: str) -> Screen | None:
        """The closer look at one of its options, or None if there is no such option. `pick` comes
        from the browser, so it is only ever compared with what the pack knows."""
        ...


@runtime_checkable
class Finds(Protocol):
    """A screen whose view has questions `behind` it."""

    def find(self, question_id: str) -> Question | None:
        """The question with this id, without drawing the screen again, or None. The id comes from
        the browser, as `pick` does."""
        ...


@dataclass(frozen=True)
class Heard:
    """What a typed question came to, as a sentence of lists."""

    pick: str | None  # the sentence it filled in, or None if none comes close
    said: str = ""  # that sentence in words, for the trace
    note: str = ""  # what was assumed, or why it was declined
    # The sentence is only the nearest thing: what was typed is not answered, and `note` says why.
    declined: bool = False


@runtime_checkable
class Hears(Screen, Protocol):
    """A screen with a `Sentence` that typed words can fill in."""

    def hear(self, text: str) -> Heard:
        """No model may run here. Words that the sentence has no place for are never dropped: then
        it is declined. Raises ReadingUnavailable when the pack's own data can't be read."""
        ...


def screen_json(view: ScreenView, asked: Sequence[Question]) -> dict[str, Any]:
    """What the browser gets. Refuses a figure whose question was not asked: a number with no
    question behind it can't be checked, so it must not be shown."""
    known = {question.id for question in asked}
    blocks: list[dict[str, Any]] = []
    for block in view.blocks:
        if isinstance(block, Lines):
            named = {line.question for line in block.lines}
        elif isinstance(block, Sliders):
            named = {slider.question for slider in block.sliders}
        elif isinstance(block, Notices):
            named = {item.question for item in block.items}
        elif isinstance(block, Differences):
            named = {block.question, *(item.question for item in block.items)}
        elif isinstance(block, Listing):
            named = {block.question, *(row.question for row in block.rows if row.question)}
        elif isinstance(block, Paragraph):
            named = {piece.question for piece in block.said if isinstance(piece, Fact)}
            plain = [block.start, *(piece for piece in block.said if isinstance(piece, str))]
            if any(char.isdigit() for text in plain for char in text):
                raise SurfaceError(f"a sentence holds a number that names no question: {block}")
        else:
            named = (
                set[str]() if isinstance(block, QueueLink | Choice | Sentence) else {block.question}
            )
        if not named <= known:
            raise SurfaceError(f"the screen shows a figure for a question it did not ask: {block}")
        blocks.append({"type": BLOCK_NAMES[type(block)], **asdict(block, dict_factory=_numbers)})
    return {
        "headline": view.headline,
        "summary": view.summary,
        "blocks": blocks,
        "limits": list(view.limits),
    }


def _numbers(fields: list[tuple[str, Any]]) -> dict[str, Any]:
    """Sizes as plain numbers. They only set how long a bar is; `value` holds the exact text."""
    return {name: float(v) if isinstance(v, Decimal) else v for name, v in fields}


# --- the agent's own record ---


@dataclass(frozen=True)
class Tally:
    """What people decided about one month's suggestions from one source."""

    month: str  # as the person reads it, with its year
    kept: int
    changed: int  # another choice was made instead, then or since
    dropped: int  # rejected, with no choice made


@dataclass(frozen=True)
class Source:
    """One way suggestions are made. Each is counted apart: a rule a person approved and a model's
    guess are not the same skill."""

    label: str
    months: Sequence[Tally]  # oldest first


@dataclass(frozen=True)
class Taught:
    """Something a person taught the agent. Taking it back is a change like any other, so it names
    the pack's form that proposes it, and what to put in it."""

    label: str
    detail: str
    form: str
    values: Mapping[str, str]
    under: str = ""  # a heading for it and those after it, in a long list


@dataclass(frozen=True)
class Record:
    sources: Sequence[Source] = ()
    taught: Sequence[Taught] = ()
    limits: Sequence[tuple[str, str]] = ()  # what the pack adds to the harness's own


class TrackRecord(Protocol):
    def read(self, conn: Connection) -> Record:
        """Counted from what is stored now. Reads only."""
        ...


# --- since the person last looked ---


@dataclass(frozen=True)
class Happened:
    label: str
    detail: str


class News(Protocol):
    def since(
        self, conn: Connection, member: UUID, seen: datetime, started: datetime
    ) -> Sequence[Happened]:
        """What changed after `seen`, for this member, in the pack's words. `started` is when this
        visit began: what they did since then is not news to them. Reads only."""
        ...


# --- all of it ---


@dataclass(frozen=True)
class Wording:
    """What the pack calls things, where the page has to name them. The defaults name nothing."""

    example: str = "What would you like to know?"  # in the empty question box
    item: str = "item"  # one thing in the review queue
    group: str = "group"  # what a group of them has in common
    guarded: str = "choice or rule"  # "No ... changes without approval"


@dataclass(frozen=True)
class PackSurface:
    # A page of sentences that says what matters now, and which of the screens come with it, by
    # name. Those are closed until the person opens one. See docs/adr/0048-a-page-of-sentences.md.
    letter: Screen | None = None
    enclosed: Sequence[str] = ()
    # Beside the letter: a question to change word by word. Its screen draws a `Sentence`.
    asking: Screen | None = None
    queue: ReviewQueue | None = None
    forms: Sequence[Form] = ()
    importer: FileImporter | None = None
    starting: Starting | None = None
    screens: Sequence[Screen] = ()
    record: TrackRecord | None = None
    news: News | None = None
    wording: Wording = Wording()

    def __post_init__(self) -> None:
        names = [screen.name for screen in self.every_screen()]
        if len(set(names)) != len(names):
            raise ValueError("two screens of a pack have the same name")
        if unknown := set(self.enclosed) - {screen.name for screen in self.screens}:
            raise ValueError(f"the letter encloses screens the pack doesn't have: {unknown}")

    def every_screen(self) -> Sequence[Screen]:
        beside = (self.letter, self.asking)
        return (*(screen for screen in beside if screen is not None), *self.screens)
