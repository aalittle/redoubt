"""The Home screen: where this month stands, from fixed questions. No question is read.

A reading covers whole months, so this never compares part of a month with a whole one. It says what
this month has come to so far, and compares the last full month with a usual one.
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import Decimal

from household_finance.reading import FinanceReader, FinanceReading, months_back
from redoubt.surface import (
    Answers,
    Block,
    Figure,
    Listing,
    Point,
    Question,
    QueueLink,
    Row,
    ScreenView,
    Series,
)
from redoubt.tools import ToolResult

BY_MONTH, THIS_MONTH = "by_month", "this_month"
# One trip can be bigger than a month of everything else, and then no month looks usual. It is left
# out of the monthly figures, and the screen says so each time.
UNEVEN = "Travel"
USUAL_FROM = 12  # full months a usual month is worked out from
ENOUGH = 3  # fewer full months than this say little about a usual one
SETTLE_HERE = 3  # stores to give a category without leaving Home: more would be a chore
CANT_TELL = "Can't tell"
NO_CATEGORY = "No category yet"


def money(amount: Decimal) -> str:
    return f"{'-' if amount < 0 else ''}${abs(amount):,.2f}"


def month_name(month: str) -> str:
    return f"{date(int(month[:4]), int(month[5:]), 1):%B %Y}"


def totals(answer: ToolResult | None) -> dict[str | None, Decimal] | None:
    """{first column: total}, or None if there is no answer."""
    if answer is None or answer.table is None:
        return None
    return {row[0]: Decimal(row[1] or 0) for row in answer.table.rows}


class HomeScreen:
    name = "home"
    title = "Home"

    def __init__(
        self,
        reader: FinanceReader,
        today: date,
        rows: Callable[[str], ToolResult],
    ) -> None:
        self.reader = reader
        self.today = today
        self._rows = rows
        # This month and the ones before it. One more than a usual month needs, because the first
        # month of a new household may have started part way through.
        self.months = months_back(today, USUAL_FROM + 2)
        self.uneven = [UNEVEN] if UNEVEN in reader.vocab.categories else []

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
            self._question(THIS_MONTH, f"Spending in {self._now()}, by category", this_month),
        ]

    def _question(self, name: str, label: str, reading: FinanceReading) -> Question:
        stated = self.reader.stated(reading)
        return Question(name, label, stated, self.reader.rows_sql(reading))

    def run(self, sql: str) -> ToolResult:
        return self.reader.run(sql)

    def rows(self, sql: str) -> ToolResult:
        return self._rows(sql)

    def _now(self) -> str:
        return month_name(self.months[-1])

    def draw(self, answers: Answers) -> ScreenView:
        by_month, by_category = totals(answers[BY_MONTH]), totals(answers[THIS_MONTH])
        now = f"{self.today:%B}"
        blocks: list[Block] = []
        if by_month is None:
            headline = f"{CANT_TELL} how {now} is going"
            summary = "The months could not be added up."
        elif not by_month:
            headline, summary = "Nothing to show yet", "Import a bank file, and this fills in."
        else:
            headline, summary = self._months(by_month, blocks)
        self._categories(by_category, blocks, now)
        return ScreenView(headline, summary, blocks, self._limits(by_category))

    def _months(
        self, by_month: Mapping[str | None, Decimal], blocks: list[Block]
    ) -> tuple[str, str]:
        *before, this = self.months
        now, spent = f"{self.today:%B}", by_month.get(this, Decimal(0))
        as_of = f"As of {self.today:%B} {self.today.day}"
        blocks.append(Figure(f"{now} so far", money(spent), BY_MONTH, as_of))
        started = min(month for month in by_month if month is not None)
        full = [month for month in before if month > started]
        usual: Decimal | None = None
        if len(full) >= ENOUGH:
            # A month with no rows between two others is a month with no spending.
            usual = sum((by_month.get(m, Decimal(0)) for m in full), Decimal(0)) / len(full)
            span = f"{month_name(full[0])} to {month_name(full[-1])}"
            blocks.append(Figure("A usual month", money(usual), BY_MONTH, f"The average, {span}"))
            last = by_month.get(full[-1], Decimal(0))
            gap = last - usual
            side = "over" if gap > 0 else "under"
            note = "The same as usual" if gap == 0 else f"{money(abs(gap))} {side} a usual month"
            blocks.append(Figure(month_name(full[-1]), money(last), BY_MONTH, note))
        points: list[Point] = []
        for month in self.months:
            if month >= started:
                total = by_month.get(month, Decimal(0))
                points.append(Point(month_name(month), total, money(total), month == this))
        blocks.append(Series("Each month", points, BY_MONTH, f"{month_name(this)} is not over yet"))
        headline = f"You've spent {money(spent)} so far in {now}"
        if usual is None:
            return headline, f"A usual month needs {ENOUGH} full months of data first."
        return headline, (
            f"A usual month comes to {money(usual)}. {now} isn't over, so the two can't be"
            " compared yet."
        )

    def _categories(
        self, found: Mapping[str | None, Decimal] | None, blocks: list[Block], now: str
    ) -> None:
        label = f"Where it went in {now}"
        if found is None:
            blocks.append(Figure(label, CANT_TELL, THIS_MONTH))
            return
        if not found:
            return
        parts = sorted(found.items(), key=lambda item: (-item[1], item[0] or ""))
        rows = [Row(name or NO_CATEGORY, amount, money(amount)) for name, amount in parts]
        total = sum(found.values(), Decimal(0))
        blocks.append(Listing(label, rows, THIS_MONTH, f"{money(total)} in all"))
        note = "Some purchases from other months have no category yet."
        if None in found:
            unfiled = money(found[None])
            note = f"{unfiled} of {now} has no category yet, so another line may be too low."
        blocks.append(QueueLink("See them all in Review", note, SETTLE_HERE))

    def _limits(self, by_category: Mapping[str | None, Decimal] | None) -> list[str]:
        limits: list[str] = []
        if self.uneven:
            trips = (by_category or {}).get(UNEVEN)
            so_far = f" {self.today:%B} has {money(trips)} of it." if trips else ""
            limits.append(
                f"{UNEVEN} is left out of the monthly figures, because one trip can hide everything"
                f" else.{so_far} It is in the list of categories."
            )
        if out := self.reader.vocab.left_out:
            limits.append(f"Left out of every total, because you chose to: {', '.join(out)}.")
        limits.append("Pending purchases count. Income and moves between your accounts don't.")
        return limits
