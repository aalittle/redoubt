"""The Home screen: where this month stands, from fixed questions. No question is read.

Part of a month is never compared with a whole one. This month so far is compared with where past
months were on the same day, and the last full month with a usual one.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from household_finance.flags import Flags
from household_finance.kinds import INCOME
from household_finance.left_out import LEAVE_OUT, question, tile
from household_finance.money_question import MONEY_IN, MoneyQuestions
from household_finance.pace import FOR_FINISH, Pace, pace
from household_finance.reading import FinanceReader, FinanceReading, months_back
from household_finance.splits import SHOWN_NAME
from redoubt.reading import Reading, ReadingField
from redoubt.surface import (
    Answers,
    Block,
    Buildup,
    BuildupNames,
    Figure,
    Listing,
    Point,
    Question,
    QueueLink,
    Row,
    ScreenView,
    Span,
)
from redoubt.tools import ToolResult

BY_MONTH, BY_DAY = "by_month", "by_day"
THIS_MONTH, UNFILED = "this_month", "unfiled"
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

    def run(self, sql: str) -> ToolResult:
        # The runner for rows, because a year of days is more rows than the reader's gives. It is
        # the same read role and isolation, and says when there were more.
        return self._rows(sql)

    def rows(self, sql: str) -> ToolResult:
        return self._rows(sql)

    def find(self, question_id: str) -> Question | None:
        return self.money_in.find(question_id)

    def _now(self) -> str:
        return month_name(self.months[-1])

    def draw(self, answers: Answers) -> ScreenView:
        by_month, by_category = totals(answers[BY_MONTH]), totals(answers[THIS_MONTH])
        now = f"{self.today:%B}"
        # What a deposit is decides every total, so that comes first, one question at a time.
        found = self.money_in.waiting(answers[MONEY_IN])
        first = next((one for one in found or () if not one.unsure), None)
        if first is not None:
            many = sum(1 for one in found or () if not one.unsure)
            return ScreenView(
                f"{'One question' if many == 1 else f'{many} questions'} before the total",
                "Money that comes in can be pay, a payment or a refund. The bank doesn't say.",
                [self.money_in.block(first)],
                ["No total counts this money until you answer."],
                [self.money_in.behind(first)],
            )
        blocks: list[Block] = []
        checked: list[str] = []
        if by_month is None:
            headline = f"{CANT_TELL} how {now} is going"
            summary = "The months could not be added up."
        elif not by_month:
            headline, summary = "Nothing to show yet", "Import a bank file, and this fills in."
        else:
            headline, summary = self._months(by_month, blocks)
            flagged = self.flags.block(answers)
            aside = tile(answers)
            blocks += [block for block in (aside, flagged) if block is not None]
            checked = [self.flags.limit(flagged)]
            summary = self._pace(by_month, totals(answers[BY_DAY]), blocks) or summary
        unfiled = totals(answers[UNFILED])
        self._categories(by_category, unfiled, blocks, now)
        limits = [*self._limits(by_category, unfiled, blocks), *checked]
        if found is None:
            limits.append("Whether some money in still needs an answer from you can't be read now.")
        unsure = found or []
        blocks += [self.money_in.block(one) for one in unsure]
        behind = [self.money_in.behind(one) for one in unsure]
        return ScreenView(headline, summary, blocks, limits, behind)

    def _months(
        self, by_month: Mapping[str | None, Decimal], blocks: list[Block]
    ) -> tuple[str, str]:
        now, spent = f"{self.today:%B}", by_month.get(self.months[-1], Decimal(0))
        as_of = f"As of {self.today:%B} {self.today.day}{self.aside(self.months[-1:])}"
        blocks.append(Figure(f"{now} so far", money(spent), BY_MONTH, as_of))
        full = self.full_months(by_month)
        usual: Decimal | None = None
        if len(full) >= ENOUGH:
            # A month with no rows between two others is a month with no spending.
            usual = sum((by_month.get(m, Decimal(0)) for m in full), Decimal(0)) / len(full)
            span = f"{month_name(full[0])} to {month_name(full[-1])}"
            average = f"The average, {span}{self.aside(full)}"
            blocks.append(Figure("A usual month", money(usual), BY_MONTH, average))
            last = by_month.get(full[-1], Decimal(0))
            gap = last - usual
            side = "over" if gap > 0 else "under"
            note = "The same as usual" if gap == 0 else f"{money(abs(gap))} {side} a usual month"
            note += self.aside(full[-1:])
            blocks.append(Figure(month_name(full[-1]), money(last), BY_MONTH, note))
        headline = f"You've spent {money(spent)} so far in {now}"
        if usual is None:
            return headline, f"A usual month needs {ENOUGH} full months of data first."
        return headline, (
            f"A usual month comes to {money(usual)}. {now} isn't over, so the two can't be"
            " compared yet."
        )

    def aside(self, months: list[str], excluded: list[str] | None = None) -> str:
        """What a person left out of these months, to put after what a figure says."""
        without = self.uneven if excluded is None else excluded
        said = self.reader.left_out(FinanceReading(months=months, excluded_categories=without))
        return f". Without {said}" if said else ""

    def full_months(self, by_month: Mapping[str | None, Decimal]) -> list[str]:
        started = min(month for month in by_month if month is not None)
        return [month for month in self.months[:-1] if month > started]

    def _pace(
        self,
        by_month: Mapping[str | None, Decimal],
        by_day: Mapping[str | None, Decimal] | None,
        blocks: list[Block],
    ) -> str | None:
        """Adds the chart, and returns how this month compares with a usual one on the same day."""
        full = self.full_months(by_month)
        now = f"{self.today:%B}"
        label = f"Where {now} is heading"
        if len(full) < ENOUGH:
            return None  # the summary already says that a usual month needs more
        if by_day is None:
            blocks.append(Figure(label, CANT_TELL, BY_DAY))
            return None
        found = self.day_by_day(by_day, full)
        if found is None:
            return None
        blocks.append(self.buildup(label, found))
        day = len(found.so_far)
        gap = found.so_far[-1] - found.usual[day - 1]
        by_then = f"By {now} {day}, a usual month had come to {money(found.usual[day - 1])}."
        if money(abs(gap)) == money(Decimal(0)):
            return f"{by_then} This one has come to the same."
        return f"{by_then} This one is {money(abs(gap))} {'over' if gap > 0 else 'under'} that."

    def day_by_day(self, by_day: Mapping[str | None, Decimal], full: Sequence[str]) -> Pace | None:
        dated = {day: total for day, total in by_day.items() if day is not None}
        return pace(self.months[-1], dated, full)

    def buildup(self, label: str, found: Pace) -> Buildup:
        """The chart, on Home and in the letter."""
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

    def _categories(
        self,
        found: Mapping[str | None, Decimal] | None,
        unfiled: Mapping[str | None, Decimal] | None,
        blocks: list[Block],
        now: str,
    ) -> None:
        label = f"Where it went in {now}"
        if found is None:
            blocks.append(Figure(label, CANT_TELL, THIS_MONTH))
            return
        if not found:
            return
        # A category with nothing filed yet still gets a line, if something is suggested for it.
        no_line = {INCOME, *(self.reader.vocab.left_out or ())}
        waiting = {name for name in unfiled or () if name is not None and name not in no_line}
        parts = {**dict.fromkeys(sorted(waiting), Decimal(0)), **found}
        ordered = sorted(parts.items(), key=lambda item: (-item[1], item[0] or ""))
        rows = [self._row(name, amount, unfiled) for name, amount in ordered]
        total = sum(found.values(), Decimal(0))
        in_all = f"{money(total)} in all{self.aside(self.months[-1:], [])}"
        blocks.append(Listing(label, rows, THIS_MONTH, in_all))
        note = "Some purchases from other months have no category yet."
        if None in found:
            still_open = money(found[None])
            note = f"{still_open} of {now} has no category yet, so some of its lines are ranges."
        blocks.append(QueueLink("See them all in Review", note, SETTLE_HERE))

    @staticmethod
    def _row(name: str | None, filed: Decimal, unfiled: Mapping[str | None, Decimal] | None) -> Row:
        if name is None:
            return Row(NO_CATEGORY, filed, money(filed))
        if unfiled is None:  # what could join it is not known, so this is only the low end
            return Row(name, filed, f"{money(filed)} or more")
        # What is suggested for this category, and what nothing is suggested for.
        more = unfiled.get(name, Decimal(0)) + unfiled.get(None, Decimal(0))
        if not more:
            return Row(name, filed, money(filed))
        return Row(name, filed, f"{money(filed)} to {money(filed + more)}", filed + more)

    def _limits(
        self,
        by_category: Mapping[str | None, Decimal] | None,
        unfiled: Mapping[str | None, Decimal] | None,
        blocks: Sequence[Block],
    ) -> list[str]:
        limits: list[str] = []
        if self.uneven:
            trips = (by_category or {}).get(UNEVEN)
            where = f" {self.today:%B} has {money(trips)} of it." if trips else ""
            # Said from what is drawn: a month without a trip has no such line to point to.
            if any(row.label == UNEVEN for b in blocks if isinstance(b, Listing) for row in b.rows):
                where += " It is in the list of categories."
            elif by_category is not None:
                where = f" {self.today:%B} has none filed so far."
            limits.append(
                f"{UNEVEN} is left out of the monthly figures, because one trip can hide everything"
                f" else.{where}"
            )
        if out := self.reader.vocab.left_out:
            limits.append(f"Left out of every total, because you chose to: {', '.join(out)}.")
        if by_category and unfiled:
            limits.append(
                "A range starts at what is filed, and ends with every purchase that could still"
                " join it. A refund with no category yet could take a line lower."
            )
        if any(isinstance(block, Buildup) and block.ends for block in blocks):
            limits.append(
                f"Where {self.today:%B} could finish adds the least and the most that a past month"
                " added after the same day. It knows nothing of what you plan. If one account's"
                " newest file ends sooner than another's, both ends are too low."
            )
        limits.append("Pending purchases count. Income and moves between your accounts don't.")
        return limits
