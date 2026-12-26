"""Where this month stands, from fixed questions. No question is read.

Part of a month is never compared with a whole one. This month so far is compared with where past
months were on the same day, and the last full month with a usual one.
"""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from household_finance.flags import Flags
from household_finance.left_out import LEAVE_OUT, question
from household_finance.money_question import MoneyQuestions
from household_finance.pace import FOR_FINISH, Pace, pace
from household_finance.reading import FinanceReader, FinanceReading, months_back
from household_finance.splits import SHOWN_NAME
from redoubt.reading import Reading, ReadingField
from redoubt.surface import (
    Buildup,
    BuildupNames,
    Point,
    Question,
    Span,
)
from redoubt.tools import ToolResult

BY_MONTH, BY_DAY = "by_month", "by_day"
THIS_MONTH, UNFILED = "this_month", "unfiled"
# One trip can be bigger than a month of everything else, and then no month looks usual. It is left
# out of the monthly figures, and the letter says so each time.
UNEVEN = "Travel"
USUAL_FROM = 12  # full months a usual month is worked out from
ENOUGH = 3  # fewer full months than this say little about a usual one
CANT_TELL = "Can't tell"
NO_CATEGORY = "No category yet"


def money(amount: Decimal) -> str:
    return f"{'-' if amount < 0 else ''}${abs(amount):,.2f}"


def whole(amount: Decimal, rounding: str = ROUND_FLOOR) -> str:
    """Whole dollars. Cents on a guess about the end of the month would look exact."""
    dollars = amount.quantize(Decimal(1), rounding=rounding)
    return f"{'-' if dollars < 0 else ''}${abs(dollars):,}"


def month_name(month: str) -> str:
    return f"{date(int(month[:4]), int(month[5:]), 1):%B %Y}"


def marks(most: Decimal) -> list[Decimal]:
    """At most five round amounts for a scale, the last one not under `most`."""
    step = Decimal(1)
    while True:
        for times in (1, 2, 5):
            if most <= 5 * times * step:
                size = times * step
                many = int((most / size).to_integral_value(ROUND_CEILING))
                return [size * n for n in range(1, max(1, many) + 1)]
        step *= 10


def totals(answer: ToolResult | None) -> dict[str | None, Decimal] | None:
    """{first column: total}, or None if there is no answer."""
    if answer is None or answer.table is None:
        return None
    return {row[0]: Decimal(row[1] or 0) for row in answer.table.rows}


class MonthFigures:
    """The questions about this month and the ones before it, and its chart. The letter asks and
    draws them, and so do the closer looks and the changing question."""

    def __init__(
        self,
        reader: FinanceReader,
        today: date,
    ) -> None:
        self.reader = reader
        self.today = today
        # This month and the ones before it. One more than a usual month needs, because the first
        # month of a new household may have started part way through.
        self.months = months_back(today, USUAL_FROM + 2)
        self.uneven = [UNEVEN] if UNEVEN in reader.vocab.categories else []
        self.flags = Flags(reader, today)
        self.money_in = MoneyQuestions(reader)

    def questions(self) -> Sequence[Question]:
        by_month = FinanceReading(
            "per_period",
            group_by="month",
            months=self.months,
            excluded_categories=self.uneven,
        )
        this_month = FinanceReading("per_group", group_by="category", months=self.months[-1:])
        return [
            self._question(BY_MONTH, "Spending in each month", by_month),
            self._by_day(by_month),
            self._question(THIS_MONTH, f"Spending in {self._now()}, by category", this_month),
            self._unfiled(),
            question(),
            self.money_in.question(),
            *self.flags.questions(),
        ]

    def _question(self, name: str, label: str, reading: FinanceReading) -> Question:
        stated = self.reader.stated(reading)
        return Question(name, label, stated, self.reader.rows_sql(reading), LEAVE_OUT)

    def _by_day(self, by_month: FinanceReading) -> Question:
        """The same rows as the months are made of, added up by date. So a month's last day always
        comes to the month's own figure. No typed question can ask for days."""
        stated = self.reader.stated(by_month)
        rows = self.reader.rows_sql(by_month)
        sql = None
        if rows is not None:
            sql = (
                f"SELECT posted_on, SUM(amount) AS total FROM ({rows}) AS counted"
                " GROUP BY posted_on ORDER BY posted_on"
            )
        fields = tuple(
            replace(field, value="day") if field.name == "group_by" else field
            for field in stated.fields
        )
        reading = Reading(fields, sql, stated.missing)
        return Question(BY_DAY, "Spending on each day", reading, rows, LEAVE_OUT)

    def _unfiled(self) -> Question:
        """This month's purchases with no category, by what is suggested for them. Its reading is
        written here, because what is only suggested is not something a typed question can ask."""
        where = (
            "FROM ask.transactions WHERE category IS NULL AND spend > 0"
            f" AND month = '{self.months[-1]}'"
        )
        fields = (
            ReadingField("measure", "purchases with no category yet", "fixed"),
            ReadingField("group_by", "the category suggested for them, if any", "fixed"),
            ReadingField("months", self._now(), "fixed"),
        )
        total = f"SELECT suggested_category, SUM(spend) AS total {where} GROUP BY 1 ORDER BY 1"
        rows = (
            f"SELECT posted_on, {SHOWN_NAME}, suggested_category, account, id, spend AS amount"
            f" {where}"
            " ORDER BY posted_on DESC, description, amount"
        )
        label = f"Purchases in {self._now()} with no category yet"
        return Question(UNFILED, label, Reading(fields, total), rows, LEAVE_OUT)

    def find(self, question_id: str) -> Question | None:
        return self.money_in.find(question_id)

    def _now(self) -> str:
        return month_name(self.months[-1])

    def aside(self, months: list[str], excluded: list[str] | None = None) -> str:
        """What a person left out of these months, to put after what a figure says."""
        without = self.uneven if excluded is None else excluded
        said = self.reader.left_out(FinanceReading(months=months, excluded_categories=without))
        return f". Without {said}" if said else ""

    def full_months(self, by_month: Mapping[str | None, Decimal]) -> list[str]:
        started = min(month for month in by_month if month is not None)
        return [month for month in self.months[:-1] if month > started]

    def day_by_day(self, by_day: Mapping[str | None, Decimal], full: Sequence[str]) -> Pace | None:
        dated = {day: total for day, total in by_day.items() if day is not None}
        return pace(self.months[-1], dated, full)

    def buildup(self, label: str, found: Pace) -> Buildup:
        """The letter's chart."""
        now = f"{self.today:%B}"

        def points(running: Sequence[Decimal]) -> list[Point]:
            return [Point(f"{now} {day}", sum_, money(sum_)) for day, sum_ in enumerate(running, 1)]

        ends: list[Point] = []
        most = max(*found.so_far, *found.highest)
        if found.finish is not None:
            low, high = found.finish
            most = max(most, high)
            ends = [
                Point("at the least", low, whole(low)),
                Point("at the most", high, whole(high, ROUND_CEILING)),
            ]
        return Buildup(
            label,
            so_far=points(found.so_far),
            usual=points(found.usual),
            spread=[Span(*pair) for pair in zip(found.lowest, found.highest, strict=True)],
            ends=ends,
            marks=[Point(whole(size), size, whole(size)) for size in marks(most)],
            names=BuildupNames(
                so_far=now,
                usual="a usual month",
                spread="between the lowest and highest past month",
                ends="where it could finish",
            ),
            question=BY_DAY,
            note=self._finish_note(found, ends),
        )

    def _finish_note(self, found: Pace, ends: Sequence[Point]) -> str:
        now, day = f"{self.today:%B}", len(found.so_far)
        if day == len(found.usual):
            return ""  # the last day: there is nothing left to say about how it could finish
        if not ends:
            return f"Saying where {now} could finish needs {FOR_FINISH} full months of data first."
        low, high = ends
        said = f"If the rest of {now} goes like a past month, it finishes between {low.value} and"
        said = f"{said} {high.value}."
        if found.finish is not None and found.finish[0] < found.so_far[-1]:
            said = f"{said} The low end is under what it is now, because refunds can still come in."
        if not found.tried:
            return f"{said} There are too few months yet to check how often that comes true."
        months = "month" if found.tried == 1 else "months"
        return (
            f"{said} Worked out the same way on day {day}, that came true in {found.held} of"
            f" {found.tried} past {months}."
        )

    def finish_limit(self, chart: Buildup) -> str | None:
        """How the finish is worked out, where the chart has one."""
        if not chart.ends:
            return None
        return (
            f"Where {self.today:%B} could finish adds the least and the most that a past month"
            " added after the same day. It knows nothing of what you plan. If one account's"
            " newest file ends sooner than another's, both ends are too low."
        )
