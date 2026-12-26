"""A question whose words are lists: what to ask, about what, when, and beside what.

There is no text to misread, so no model runs. Each sentence states a whole `FinanceReading`, and
the same code as for a typed question builds its SQL. A few of them open a screen that already
answers them: regular payments, and what made a month differ.

Every word that comes back is compared with these lists and never put into SQL. `typed.py` fills
the lists in from a typed question. See ADR 0055.
"""

from calendar import monthrange
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from household_finance.explain import category_question
from household_finance.home import BY_MONTH, CANT_TELL, ENOUGH, MonthFigures, money, month_name
from household_finance.left_out import LEAVE_OUT
from household_finance.letter import store_question, to_read
from household_finance.reading import FinanceReader, FinanceReading, months_back
from household_finance.regular_screen import RegularScreen
from household_finance.year import YearScreen
from redoubt.reading import Reading
from redoubt.surface import (
    Answers,
    Block,
    Figure,
    Finds,
    Listing,
    Option,
    Point,
    Question,
    Row,
    Screen,
    ScreenView,
    Sentence,
    Series,
    Word,
)
from redoubt.tools import ToolResult

SPENT, CAME_IN, STORES, CATEGORIES = "spent", "came_in", "stores", "categories"
BIGGEST, REGULAR, DIFFERED = "biggest", "regular", "differed"
WHAT = {
    SPENT: "How much did we spend",
    CAME_IN: "How much income came in",
    STORES: "Which stores took the most",
    CATEGORIES: "Which categories took the most",
    BIGGEST: "What cost us the most",
    REGULAR: "What do we pay every month",
    DIFFERED: "What was different from usual",
}
ALL, BUT_UNEVEN = "all", "but_uneven"
USUAL, BEFORE, NOTHING = "usual", "before", "nothing"
BESIDE = {USUAL: "a usual month", BEFORE: "the month before", NOTHING: "nothing else"}
RANGES = (3, 6, 12)  # full months
THIS_YEAR, LAST_YEAR = "this_year", "last_year"
LISTED = 10  # stores or purchases in a list
SHOWN = 12  # months in the chart
ASKED, EACH, LIST = "asked", "each_month", "list"


@dataclass(frozen=True)
class Asked:
    """The chosen word of each list."""

    what: str
    about: str
    when: str
    beside: str

    @property
    def pick(self) -> str:
        return ".".join((self.what, self.about, self.when, self.beside))


@dataclass(frozen=True)
class About:
    """What a question can be about, and the part of a reading that says so."""

    label: str
    under: str = ""
    categories: tuple[str, ...] = ()
    stores: tuple[str, ...] = ()
    without: tuple[str, ...] = ()

    def reading(self, kind: str, months: Sequence[str], **more: str | int) -> FinanceReading:
        reading = FinanceReading(
            kind,
            categories=list(self.categories),
            merchants=list(self.stores),
            months=list(months),
            excluded_categories=list(self.without),
        )
        return replace(reading, **more)


class SentenceScreen:
    """The sentence itself, before anything is asked. Each sentence it can say is a pick."""

    name = "asking"
    title = "Ask by changing words"

    def __init__(
        self,
        home: MonthFigures,
        year: YearScreen,
        regular: RegularScreen,
        rows: Callable[[str], ToolResult],
    ) -> None:
        self.home, self.year, self.regular = home, year, regular
        self.reader: FinanceReader = home.reader
        self._rows = rows
        self.now = home.months[-1]
        self.about = self._about()
        self.when = self._when(home.today)

    def _about(self) -> dict[str, About]:
        found: dict[str, About] = {}
        uneven = tuple(self.home.uneven)
        if uneven:  # first, because it is the figure that the letter shows
            found[BUT_UNEVEN] = About(f"everything but {uneven[0]}", without=uneven)
        found[ALL] = About("everything")
        for name in self.year.categories:
            found[category_question(name)] = About(name, "Categories", categories=(name,))
        for store in sorted(self.reader.vocab.merchants):
            found[store_question(store)] = About(store.upper(), "Stores", stores=(store,))
        return found

    def _when(self, today: date) -> dict[str, tuple[str, list[str]]]:
        """{word: (as it is read, its months)}, newest first."""
        found = {
            month: (f"{month_name(month)}{' so far' if month == self.now else ''}", [month])
            for month in reversed(self.home.months[1:])  # each has the one before it to stand by
        }
        for many in RANGES:
            months = months_back(today, many + 1)[:-1]
            found[f"last_{many}"] = (f"the last {many} full months", months)
        so_far = months_back(today, today.month)
        found[THIS_YEAR] = (f"{today.year} so far", so_far)
        before = [f"{today.year - 1}-{month:02d}" for month in range(1, 13)]
        found[LAST_YEAR] = (f"all of {today.year - 1}", before)
        return found

    # --- which sentences there are ---

    @property
    def first(self) -> Asked:
        return Asked(SPENT, next(iter(self.about)), self.now, USUAL)

    def abouts(self, what: str) -> list[str]:
        """The words a kind of question has for what it is about. None: it has no such word."""
        if what in (SPENT, BIGGEST):
            return list(self.about)
        if what == STORES:
            return [key for key, about in self.about.items() if not about.stores]
        return []

    def whens(self, what: str) -> list[str]:
        if what == REGULAR:
            return []
        if what == DIFFERED:  # the month that isn't over is never explained
            return [month for month in self.when if self.year.picked(month) is not None]
        return list(self.when)

    def besides(self, what: str, when: str) -> list[str]:
        one_month = when in self.home.months
        return list(BESIDE) if what in (SPENT, CAME_IN) and one_month else []

    def fit(self, asked: Asked) -> Asked:
        """The nearest sentence that can be said: a word that has no place any more goes back to the
        first in its list."""

        def one_of(chosen: str, words: Sequence[str], otherwise: str) -> str:
            return chosen if chosen in words else (words[0] if words else otherwise)

        about = one_of(asked.about, self.abouts(asked.what), ALL)
        when = one_of(asked.when, self.whens(asked.what), self.now)
        beside = one_of(asked.beside, self.besides(asked.what, when), NOTHING)
        return Asked(asked.what, about, when, beside)

    def words(self, asked: Asked) -> Sentence:
        def options(keys: Sequence[str], label: Callable[[str], Option]) -> list[Option]:
            return [label(key) for key in keys]

        about = self.about[asked.about]
        before = {SPENT: "at" if about.stores else "on", STORES: "of", BIGGEST: "out of"}
        return Sentence(
            [
                Word("What to ask", "", [Option(*pair) for pair in WHAT.items()], asked.what),
                Word(
                    "About what",
                    before.get(asked.what, ""),
                    options(
                        self.abouts(asked.what),
                        lambda key: Option(key, self.about[key].label, self.about[key].under),
                    ),
                    asked.about,
                ),
                Word(
                    "When",
                    "in",
                    options(self.whens(asked.what), lambda key: Option(key, self.when[key][0])),
                    asked.when,
                ),
                Word(
                    "Next to what",
                    ", next to",
                    options(
                        self.besides(asked.what, asked.when),
                        lambda key: Option(key, BESIDE[key]),
                    ),
                    asked.beside,
                ),
            ]
        )

    def said(self, asked: Asked) -> str:
        """The sentence as a person reads it."""
        parts: list[str] = []
        for word in self.words(asked).words:
            label = next((o.label for o in word.options if o.pick == word.chosen), None)
            if label is not None and label != BESIDE[NOTHING]:
                parts += [word.before, label]
        return " ".join(filter(None, parts)).replace(" ,", ",") + "?"

    # --- the screen ---

    def questions(self) -> Sequence[Question]:
        return []

    def run(self, sql: str) -> ToolResult:
        return self._rows(sql)

    def rows(self, sql: str) -> ToolResult:
        return self._rows(sql)

    def draw(self, answers: Answers) -> ScreenView:
        return ScreenView("", "", [self.words(self.first)])

    def picked(self, pick: str) -> Screen | None:
        parts = pick.split(".")
        if len(parts) != 4:
            return None
        asked = Asked(*parts)
        known = (WHAT, self.about, self.when, BESIDE)
        if any(part not in words for part, words in zip(parts, known, strict=True)):
            return None
        asked = self.fit(asked)
        if asked.what in (SPENT, CAME_IN):
            return Amount(self, asked)
        if asked.what in (STORES, CATEGORIES):
            return Ranking(self, asked)
        if asked.what == BIGGEST:
            return Biggest(self, asked)
        other = self.regular if asked.what == REGULAR else self.year.picked(asked.when)
        return None if other is None else Elsewhere(self, asked, other)


class _Answer:
    """One sentence, and what it comes to."""

    name = SentenceScreen.name

    def __init__(self, sheet: SentenceScreen, asked: Asked) -> None:
        self.sheet, self.asked = sheet, asked
        self.reader = sheet.reader
        self.title = sheet.said(asked)
        self.about = sheet.about[asked.about]
        self.when, self.months = sheet.when[asked.when]
        self.now = sheet.now

    def run(self, sql: str) -> ToolResult:
        return self.sheet.run(sql)

    def rows(self, sql: str) -> ToolResult:
        return self.sheet.rows(sql)

    def _question(self, name: str, label: str, reading: FinanceReading) -> Question:
        stated, rows = self.reader.stated(reading), self.reader.rows_sql(reading)
        # Money in can't be left out of what was spent, so its rows have no button.
        action = None if self.asked.what == CAME_IN else LEAVE_OUT
        return to_read(Question(name, label, stated, rows, action))

    def _by_month(self) -> Question:
        """As in `home.py`. It says when the records start, and which months are whole."""
        every = FinanceReading(
            "per_period",
            group_by="month",
            months=sorted({*self.sheet.home.months, *self.months}),
            excluded_categories=self.sheet.home.uneven,
        )
        return self._question(BY_MONTH, "Spending in each month", every)

    def _since(self, answers: Answers) -> str:
        """Said when the records don't reach back to all of the time that was asked about."""
        every = _months(answers[BY_MONTH])
        if every is None:
            return "I can't tell when your records start."
        started = min(every, default=self.months[0])
        return "" if started <= self.months[0] else f"Your records start in {month_name(started)}."

    def _view(
        self,
        headline: str,
        summary: str,
        blocks: Sequence[Block],
        limits: Sequence[str],
        behind: Sequence[Question] = (),
    ) -> ScreenView:
        sentence = self.sheet.words(self.asked)
        return ScreenView(headline, summary, [sentence, *blocks], limits, behind)

    def _limits(self, reading: FinanceReading) -> list[str]:
        """What this answer does not count."""
        limits: list[str] = []
        if aside := self.reader.left_out(reading):
            limits.append(f"Not counted: {aside}.")
        if reading.measure == "income":
            limits.append("Income is money in that you filed as Income. Nothing else counts.")
            return limits
        if self.about.categories:
            limits.append("A purchase with no category yet is not in this, whatever it was for.")
        elif self.about.without:
            left = ", ".join(self.about.without)
            limits.append(f"{left} is left out, as in the letter. Choose 'everything' to count it.")
        if out := [
            name for name in self.reader.vocab.left_out or () if name not in self.about.categories
        ]:
            limits.append(f"Left out of every total, because you chose to: {', '.join(out)}.")
        limits.append("Refunds are taken off. Pending purchases count.")
        return limits


class Amount(_Answer):
    """What it came to, beside a usual month or the one before, and each month of a year."""

    def __init__(self, sheet: SentenceScreen, asked: Asked) -> None:
        super().__init__(sheet, asked)
        self.income = asked.what == CAME_IN
        self.what = "income" if self.income else self.about.label
        self.window = sorted({*sheet.home.months, *self.months})

    def _reading(self, kind: str, months: Sequence[str]) -> FinanceReading:
        if self.income:
            reading = FinanceReading(kind, "income", months=list(months))
        else:
            reading = self.about.reading(kind, months)
        return replace(reading, group_by="month" if kind == "per_period" else None)

    def questions(self) -> Sequence[Question]:
        what = self.what[0].upper() + self.what[1:]
        return [
            self._question(ASKED, f"{what} in {self.when}", self._reading("total", self.months)),
            self._each(what),
            self._by_month(),
        ]

    def _each(self, what: str) -> Question:
        """Each month, whole and up to the same day as this one. The day is the last one with
        anything on it, as in the letter: the newest file may have ended before today."""
        reading = self._reading("per_period", self.window)
        asked = self._question(EACH, f"{what} in each month", reading)
        if asked.reading.sql is None or asked.rows_sql is None:
            return asked
        length = monthrange(int(self.now[:4]), int(self.now[5:]))[1]
        day = "EXTRACT(DAY FROM posted_on)"
        without = ""
        if self.sheet.home.uneven:  # so that this is the letter's day
            without = f" AND (category IS NULL OR category <> '{self.sheet.home.uneven[0]}')"
        # Pay is often on days with nothing bought, so for income any row will do.
        counts = "" if self.income else f" AND spend <> 0{without}"
        sql = (
            f"WITH stop AS (SELECT MAX({day}) AS day FROM ask.transactions"
            f" WHERE month = '{self.now}'{counts})"
            " SELECT to_char(posted_on, 'YYYY-MM') AS month, SUM(amount) AS total,"
            f" SUM(amount) FILTER (WHERE {day} <= stop.day OR stop.day = {length}) AS by_then,"
            f" MAX(stop.day)::int AS day FROM ({asked.rows_sql}) AS counted CROSS JOIN stop"
            " GROUP BY 1 ORDER BY 1"
        )
        fields = tuple(
            replace(field, value="month, whole and up to the same day as this one")
            if field.name == "group_by"
            else field
            for field in asked.reading.fields
        )
        return replace(asked, reading=Reading(fields, sql, asked.reading.missing))

    def draw(self, answers: Answers) -> ScreenView:
        limits = self._limits(self._reading("total", self.months))
        found = answers[ASKED]
        if found is None or found.table is None:
            return self._view(f"{CANT_TELL} what this came to", "Try again.", (), limits)
        total = Decimal(found.table.rows[0][0] or 0)
        what = self.what[0].upper() + self.what[1:]
        headline = f"{what} came to {money(total)} in {self.when}"
        blocks: list[Block] = [Figure(self.when[0].upper() + self.when[1:], money(total), ASKED)]
        months, every = _months(answers[EACH]), _months(answers[BY_MONTH])
        if months is None or every is None:
            why = "The other months could not be added up, so there is nothing to put beside it."
            return self._view(headline, why, blocks, limits)
        summary = self._beside(total, months, every, blocks) or self._since(answers)
        if every:
            shown = [m for m in self.sheet.home.months[-SHOWN:] if m >= min(every)]
            points = [
                Point(month_name(m), *_sized(months.get(m)), unfinished=m == self.now)
                for m in shown
            ]
            blocks.append(Series(f"{what}, month by month", points, EACH))
        return self._view(headline, summary, blocks, limits)

    def _beside(
        self,
        total: Decimal,
        months: Mapping[str, "_Month"],
        every: Mapping[str, "_Month"],
        blocks: list[Block],
    ) -> str:
        """Adds the other amount, and returns how the two compare."""
        if self.asked.beside == NOTHING:
            return ""
        month = self.months[0]
        started = min(every, default=month)
        if month <= started:
            return f"Your records start in {month_name(started)}, so there is nothing to compare."
        so_far = month == self.now
        this, day = total, 0
        if so_far:
            here = months.get(month)
            day = max((one.day for one in months.values()), default=0)
            if not day:
                return f"Nothing in {month_name(month)} counts yet, so it can't be compared."
            this = here.by_then if here else Decimal(0)

        def amount(other: str) -> Decimal:
            one = months.get(other)
            return Decimal(0) if one is None else (one.by_then if so_far else one.total)

        if self.asked.beside == BEFORE:
            other = self.sheet.home.months[self.sheet.home.months.index(month) - 1]
            if other <= started:
                name = month_name(other)
                return f"{name} may have started part way through, so it can't be compared."
            beside, name, note = amount(other), month_name(other), ""
        else:
            full = [m for m in self.sheet.home.months[:-1] if m > started]
            if len(full) < ENOUGH:
                return f"I can say what is usual once there are {ENOUGH} full months."
            beside = sum(map(amount, full), Decimal(0)) / len(full)
            name, note = "A usual month", f"The average of {len(full)} full months"
        if so_far:
            by_then = f"up to day {day}"
            note = f"{note}, {by_then}" if note else by_then[0].upper() + by_then[1:]
        beside = beside.quantize(Decimal("0.01"))  # so that the three amounts shown add up
        gap = this - beside
        blocks.append(Figure(name, money(beside), EACH, note))
        what = name[0].lower() + name[1:] if name == "A usual month" else name
        if so_far:
            what = f"{what} by the same day"
        if not gap:
            return f"That is the same as {what}."
        return f"That is {money(abs(gap))} {'more' if gap > 0 else 'less'} than {what}."


class Ranking(_Answer):
    """The stores or the categories that took the most, each with its purchases."""

    def _reading(self) -> FinanceReading:
        if self.asked.what == STORES:
            return self.about.reading("top_n", self.months, group_by="merchant", n=LISTED)
        return self.about.reading("per_group", self.months, group_by="category")

    def questions(self) -> Sequence[Question]:
        return [self._question(LIST, self.title, self._reading()), self._by_month()]

    def find(self, question_id: str) -> Question | None:
        about = self.sheet.about.get(question_id)
        return None if about is None else self._behind(question_id, about)

    def _behind(self, key: str, about: About) -> Question:
        one = replace(
            self.about,
            categories=about.categories or self.about.categories,
            stores=about.stores,
        )
        label = f"{about.label} in {self.when}"
        return self._question(key, label, one.reading("total", self.months))

    def draw(self, answers: Answers) -> ScreenView:
        limits = self._limits(self._reading())
        found = answers[LIST]
        if found is None or found.table is None:
            return self._view(f"{CANT_TELL} what took the most", "Try again.", (), limits)
        stores = self.asked.what == STORES
        ordered = sorted(
            ((name, Decimal(total or 0)) for name, total in found.table.rows),
            key=lambda pair: (-pair[1], pair[0] or ""),
        )
        if not ordered:
            return self._view(f"Nothing counts in {self.when}", "", (), limits)
        rows: list[Row] = []
        behind: list[Question] = []
        for name, total in ordered:
            key = (store_question if stores else category_question)(name or "")
            about = self.sheet.about.get(key)
            if about is not None:
                behind.append(self._behind(key, about))
            label = (name or "").upper() if stores else (name or "No category yet")
            rows.append(Row(label, total, money(total), question=key if about else None))
        top = rows[0]
        headline = f"{top.label} took the most in {self.when}: {top.value}"
        note = f"The {LISTED} that took the most." if len(rows) == LISTED and stores else ""
        listing = Listing("Stores" if stores else "Categories", rows, LIST, note)
        return self._view(headline, self._since(answers), [listing], limits, behind)


class Biggest(_Answer):
    """The biggest single purchases."""

    def questions(self) -> Sequence[Question]:
        asked = self._question(LIST, self.title, self.about.reading("largest_item", self.months))
        if asked.reading.sql is None or asked.rows_sql is None:
            return [asked, self._by_month()]
        order = "ORDER BY amount DESC, posted_on DESC, description"
        fields = tuple(
            replace(field, value=f"the {LISTED} biggest purchases")
            if field.name == "kind"
            else field
            for field in asked.reading.fields
        )
        inner = asked.rows_sql
        sql = f"SELECT description, posted_on, amount FROM ({inner}) AS r {order} LIMIT {LISTED}"
        rows = f"SELECT * FROM ({inner}) AS r {order} LIMIT {LISTED}"
        reading = Reading(fields, sql, asked.reading.missing)
        return [replace(asked, reading=reading, rows_sql=rows), self._by_month()]

    def draw(self, answers: Answers) -> ScreenView:
        limits = self._limits(self.about.reading("largest_item", self.months))
        found = answers[LIST]
        if found is None or found.table is None:
            return self._view(f"{CANT_TELL} what cost the most", "Try again.", (), limits)
        rows = [
            Row(f"{name}, {_day(str(posted))}", Decimal(amount or 0), money(Decimal(amount or 0)))
            for name, posted, amount in found.table.rows
        ]
        if not rows:
            return self._view(f"No purchase counts in {self.when}", "", (), limits)
        headline = f"The biggest in {self.when} was {rows[0].value}"
        note = "One line is one purchase, before any refund for it."
        listing = Listing("Purchases", rows, LIST, note)
        return self._view(headline, self._since(answers), [listing], limits)


class Elsewhere(_Answer):
    """A question that another screen already answers: its figures, under the sentence."""

    def __init__(self, sheet: SentenceScreen, asked: Asked, other: Screen) -> None:
        super().__init__(sheet, asked)
        self.other = other

    def questions(self) -> Sequence[Question]:
        return self.other.questions()

    def run(self, sql: str) -> ToolResult:
        return self.other.run(sql)

    def rows(self, sql: str) -> ToolResult:
        return self.other.rows(sql)

    def find(self, question_id: str) -> Question | None:
        return self.other.find(question_id) if isinstance(self.other, Finds) else None

    def draw(self, answers: Answers) -> ScreenView:
        view = self.other.draw(answers)
        return replace(view, blocks=[self.sheet.words(self.asked), *view.blocks])


@dataclass(frozen=True)
class _Month:
    total: Decimal
    by_then: Decimal  # up to the same day as this month has reached
    day: int  # which day that is, or 0 if this month has nothing yet


def _months(answer: ToolResult | None) -> dict[str, _Month] | None:
    if answer is None or answer.table is None:
        return None
    return {
        str(row[0]): _Month(
            Decimal(row[1] or 0),
            Decimal((row[2] if len(row) > 2 else None) or 0),
            int((row[3] if len(row) > 3 else None) or 0),
        )
        for row in answer.table.rows
    }


def _sized(month: _Month | None) -> tuple[Decimal, str]:
    total = Decimal(0) if month is None else month.total
    return total, money(total)


def _day(iso: str) -> str:
    day = date.fromisoformat(iso[:10])
    return f"{day:%B} {day.day}"
