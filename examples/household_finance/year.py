"""The Trends screen: each month's total, and a line for each category.

It says that something changed only when `trend.py` finds more than chance. Purchases with no
category yet could be what makes a line rise or fall, so each change must also hold when they are
counted against it.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from household_finance.explain import ExplainScreen, category_question
from household_finance.home import (
    BY_MONTH,
    CANT_TELL,
    ENOUGH,
    UNEVEN,
    marks,
    money,
    month_name,
    totals,
)
from household_finance.kinds import INCOME
from household_finance.left_out import LEAVE_OUT
from household_finance.reading import FinanceReader, FinanceReading, months_back
from household_finance.splits import SHOWN_NAME
from household_finance.trend import LEAST, Change, change, compared
from redoubt.reading import Reading, ReadingField
from redoubt.surface import (
    Answers,
    Block,
    Choice,
    Figure,
    Line,
    Lines,
    Option,
    Point,
    Question,
    ScreenView,
    Series,
    Slider,
    SliderNames,
    Sliders,
)
from redoubt.tools import ToolResult

UNFILED = "unfiled"
SHOWN = 13  # this month and the twelve before it
STEPS = [Decimal(size) * 10**power for power in range(9) for size in (1, 5)]  # of a slider
Monthly = Mapping[str | None, Decimal]


@dataclass(frozen=True)
class YearFound:
    """What the year's answers come to. The Trends screen and the letter's findings both use it."""

    by_month: Monthly
    shown: list[str]
    full: list[str]
    halves: Sequence[str]  # the months a change is looked for in, or none if there are too few
    lines: Sequence[Line]
    changed: Sequence[str]
    unknown: Sequence[str]


class YearScreen:
    name = "year"
    title = "Trends"

    def __init__(
        self,
        reader: FinanceReader,
        today: date,
        rows: Callable[[str], ToolResult],
    ) -> None:
        self.reader = reader
        self._rows = rows
        # One more than is shown, to know whether the first one shown is a whole month: the first
        # month of a new household may have started part way through.
        self.months = months_back(today, SHOWN + 1)
        vocab = reader.vocab
        self.uneven = [UNEVEN] if UNEVEN in vocab.categories else []
        not_spending = {INCOME, *(vocab.left_out or ())}
        self.categories = [name for name in vocab.categories if name not in not_spending]

    def questions(self) -> Sequence[Question]:
        total = FinanceReading(
            "per_period", group_by="month", months=self.months, excluded_categories=self.uneven
        )
        asked = [self._question(BY_MONTH, "Spending in each month", total)]
        for category in self.categories:
            reading = FinanceReading(
                "per_period", group_by="month", months=self.months, categories=[category]
            )
            asked.append(
                self._question(category_question(category), f"{category} in each month", reading)
            )
        return [*asked, self._unfiled()]

    def _question(self, name: str, label: str, reading: FinanceReading) -> Question:
        rows = self.reader.rows_sql(reading)
        return Question(name, label, self.reader.stated(reading), rows, LEAVE_OUT)

    def _unfiled(self) -> Question:
        """Purchases with no category, by month and by what is suggested for them. Written here, as
        in `home.py`, because a typed question can't ask it."""
        names = ", ".join(f"'{month}'" for month in self.months)
        where = f"FROM ask.transactions WHERE category IS NULL AND spend > 0 AND month IN ({names})"
        fields = (
            ReadingField("measure", "purchases with no category yet", "fixed"),
            ReadingField("group_by", "month, and the category suggested for them, if any", "fixed"),
            ReadingField(
                "months",
                f"{month_name(self.months[0])} to {month_name(self.months[-1])}",
                "fixed",
            ),
        )
        total = (
            f"SELECT month, suggested_category, SUM(spend) AS total {where}"
            " GROUP BY 1, 2 ORDER BY 1, 2"
        )
        rows = (
            f"SELECT posted_on, {SHOWN_NAME}, suggested_category, account, id, spend AS amount"
            f" {where}"
            " ORDER BY posted_on DESC, description, amount"
        )
        label = "Purchases with no category yet"
        return Question(UNFILED, label, Reading(fields, total), rows, LEAVE_OUT)

    def run(self, sql: str) -> ToolResult:
        return self.reader.run(sql)

    def rows(self, sql: str) -> ToolResult:
        return self._rows(sql)

    def picked(self, pick: str) -> ExplainScreen | None:
        """The closer look at one full month. The one that isn't over is never compared."""
        if pick not in self.months[1:-1]:
            return None
        return ExplainScreen(self.reader, self._rows, pick, self.months[:-1], self.categories)

    def found(self, answers: Answers) -> YearFound | None:
        """None if the months could not be added up, or there are none."""
        by_month = totals(answers[BY_MONTH])
        if not by_month:
            return None
        started = min(month for month in by_month if month is not None)
        shown = [month for month in self.months[1:] if month >= started]
        full = [month for month in self.months[1:-1] if month > started]
        halves = compared(full)
        lines, changed, unknown = self._lines(answers, shown, halves)
        return YearFound(by_month, shown, full, halves, lines, changed, unknown)

    def draw(self, answers: Answers) -> ScreenView:
        by_month = totals(answers[BY_MONTH])
        if by_month is None:
            why = "The months could not be added up."
            return ScreenView(f"{CANT_TELL} how the year went", why, (), self._limits())
        found = self.found(answers)
        if found is None:
            nothing = "Import a bank file, and this fills in."
            return ScreenView("Nothing to show yet", nothing, ())
        shown, full, halves = found.shown, found.full, found.halves

        blocks: list[Block] = []
        headline = "There is no full month yet"
        if full:
            spent = sum((by_month.get(month, Decimal(0)) for month in full), Decimal(0))
            span = f"{month_name(full[0])} to {month_name(full[-1])}"
            many = f"{len(full)} full month{'s' if len(full) > 1 else ''}"
            headline = f"You spent {money(spent)} in the last {many}"
            counted = FinanceReading(months=full, excluded_categories=self.uneven)
            if aside := self.reader.left_out(counted):
                span = f"{span}. Without {aside}"
            blocks.append(Figure(f"The last {many}", money(spent), BY_MONTH, span))
        note = f"{month_name(shown[-1])} is not over yet"
        if halves and (said := _said(change(_values(by_month, halves)), halves)):
            note = f"{said} {note}"
        blocks.append(Series("Each month", self.points(by_month, shown), BY_MONTH, note))
        if len(full) >= ENOUGH:
            blocks.append(_explain(full))

        if found.lines:
            blocks.append(Lines("Each category", found.lines, "Each line has its own scale"))
        if (sliders := self._what_if(answers, full)) is not None:
            blocks.append(sliders)
        summary = _summary(halves, found.changed, found.unknown)
        return ScreenView(headline, summary, blocks, self._limits())

    def _what_if(self, answers: Answers, full: Sequence[str]) -> Sliders | None:
        """Sliders over each category's average month (ADR 0037). Arithmetic on past months, and
        nothing about what anyone should spend."""
        if len(full) < ENOUGH:
            return None
        sliders: list[tuple[Decimal, Slider]] = []
        for category in self.categories:
            by_month = totals(answers[category_question(category)])
            # A category that is empty most months has no usual month to change.
            if category in self.uneven or by_month is None:
                continue
            values = _values(by_month, full)
            average = sum(values, Decimal(0)) / len(full)
            if average <= 0 or sum(1 for value in values if value) * 2 < len(full):
                continue
            top = marks(max(values))[-1]
            past = [Point(month_name(m), v, money(v)) for m, v in zip(full, values, strict=True)]
            start = Point("on average", average, money(average))
            step = next(size for size in STEPS if top <= 200 * size)
            sliders.append(
                (average, Slider(category, start, top, step, past, category_question(category)))
            )
        if not sliders:
            return None
        sliders.sort(key=lambda pair: (-pair[0], pair[1].label))
        return Sliders(
            "What if",
            [slider for _, slider in sliders],
            times=12,
            names=SliderNames("$", "a month", "over a year", "full months"),
            note=f"Each starts at its average, {month_name(full[0])} to {month_name(full[-1])}."
            " This is arithmetic on what was filed, and not advice. Nothing is saved.",
        )

    def points(self, found: Monthly, shown: Sequence[str]) -> list[Point]:
        this = self.months[-1]
        amounts = [(month, found.get(month, Decimal(0))) for month in shown]
        return [Point(month_name(m), total, money(total), m == this) for m, total in amounts]

    def _lines(
        self, answers: Answers, shown: Sequence[str], halves: Sequence[str]
    ) -> tuple[list[Line], list[str], list[str]]:
        """(a line for each category with any spending, the largest first; those that changed; those
        that can't be told)."""
        open_rows = _open_rows(answers[UNFILED])
        found: list[tuple[Decimal, Line]] = []
        changed: list[str] = []
        unknown: list[str] = []
        for category in self.categories:
            by_month = totals(answers[category_question(category)])
            if by_month is None:
                unknown.append(category)
                continue
            if not any(by_month.get(month) for month in shown):
                continue
            said = ""
            if halves:
                filed = _values(by_month, halves)
                if change(filed).real:
                    more = None if open_rows is None else _more(open_rows, category, halves)
                    if more is not None and _holds(filed, more):
                        said = _said(change(filed), halves)
                        changed.append(category)
                    else:
                        unknown.append(category)
            points = self.points(by_month, shown)
            size = sum((point.size for point in points), Decimal(0))
            found.append((size, Line(category, points, category_question(category), said)))
        found.sort(key=lambda pair: (-pair[0], pair[1].label))
        return [line for _, line in found], changed, unknown

    def _limits(self) -> list[str]:
        limits: list[str] = []
        if self.uneven:
            limits.append(
                f"{UNEVEN} is left out of the monthly totals, because one trip can hide everything"
                " else. It has its own line."
            )
        if out := self.reader.vocab.left_out:
            limits.append(f"Left out of everything, because you chose to: {', '.join(out)}.")
        if aside := self.reader.left_out(FinanceReading(months=self.months[1:])):
            limits.append(f"No month and no line counts {aside}. The letter lists them.")
        limits.append(
            "A change is named only when it is far bigger than the usual ups and downs. Smaller"
            " real ones are missed, and it doesn't say why anything changed."
        )
        limits.append("Purchases with no category are in the monthly totals and in no line.")
        return limits


def _explain(full: Sequence[str]) -> Choice:
    return Choice(
        "Explain a month",
        "Month",
        [Option(month, month_name(month)) for month in reversed(full)],
        "Explain it",
        "What made it differ from a usual month, by category, store and purchase.",
    )


def _values(found: Monthly, months: Sequence[str]) -> list[Decimal]:
    return [found.get(month, Decimal(0)) for month in months]


def _open_rows(answer: ToolResult | None) -> dict[tuple[str, str | None], Decimal] | None:
    """{(month, suggested category): total}, or None if there is no answer."""
    if answer is None or answer.table is None:
        return None
    return {(str(row[0]), row[1]): Decimal(row[2] or 0) for row in answer.table.rows}


def _more(
    open_rows: Mapping[tuple[str, str | None], Decimal], category: str, months: Sequence[str]
) -> list[Decimal]:
    """What each month could still gain: suggested for this category, or for none."""
    zero = Decimal(0)
    return [open_rows.get((m, category), zero) + open_rows.get((m, None), zero) for m in months]


def _holds(filed: Sequence[Decimal], more: Sequence[Decimal]) -> bool:
    """Whether the change is still there if what isn't filed falls where it hurts most: in the
    lower half."""
    half = len(filed) // 2
    seen = change(filed)
    up = seen.after > seen.before
    worst = [
        total + (extra if (at < half) == up else Decimal(0))
        for at, (total, extra) in enumerate(zip(filed, more, strict=True))
    ]
    again = change(worst)
    return again.real and (again.after > again.before) == up


def _said(found: Change, months: Sequence[str]) -> str:
    """One sentence, or nothing if it could be chance."""
    if not found.real:
        return ""
    half = len(months) // 2
    way = "Up" if found.after > found.before else "Down"
    return (
        f"{way} {money(abs(found.after - found.before))} a month: {money(found.after)} on average"
        f" from {month_name(months[half])} to {month_name(months[-1])}, and"
        f" {money(found.before)} in the {half} months before."
    )


def _summary(halves: Sequence[str], changed: Sequence[str], unknown: Sequence[str]) -> str:
    if not halves:
        return f"Saying whether anything changed needs {LEAST} full months."
    half = len(halves) // 2
    if changed:
        said = f"Changed by more than chance in the last {half} months: {', '.join(changed)}."
    elif unknown:
        said = f"Nothing else changed by more than chance in the last {half} months."
    else:
        return f"No category changed by more than chance in the last {half} months."
    if unknown:
        why = "too much has no category yet, or the figures could not be read"
        also = f"{CANT_TELL} for {', '.join(unknown)}: {why}."
        return f"{said} {also}" if changed else f"{also} {said}"
    return said
