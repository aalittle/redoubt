"""The letter: one page of sentences about where this month stands.

It asks the questions in `home.py`, and one more that sets each category against a usual month up to
the same day. Every number opens what it is made of: the categories, then the stores in one, then
the purchases. It changes nothing, and no model runs. See ADR 0048.
"""

from calendar import monthrange
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256

from household_finance.explain import (
    Category,
    Part,
    both_sums,
    category_question,
    full_months_sql,
    usual_amounts,
    way,
)
from household_finance.home import (
    BY_DAY,
    BY_MONTH,
    CANT_TELL,
    ENOUGH,
    NO_CATEGORY,
    THIS_MONTH,
    UNEVEN,
    UNFILED,
    MonthFigures,
    money,
    month_name,
    totals,
)
from household_finance.kinds import INCOME
from household_finance.left_out import LEAVE_OUT, LEFT_OUT
from household_finance.money_question import MONEY_IN
from household_finance.reading import STORE_SQL, FinanceReader, FinanceReading, with_stores
from household_finance.year import YearFound, YearScreen
from redoubt.reading import Reading, ReadingField
from redoubt.surface import (
    Answers,
    Block,
    Buildup,
    Fact,
    Figure,
    Line,
    Lines,
    Listing,
    Notices,
    Paragraph,
    Question,
    QueueLink,
    Row,
    Screen,
    ScreenView,
    Way,
)
from redoubt.tools import ToolResult

BY_NOW, BY_STORE, HOW_OFTEN = "by_now", "by_store", "how_often"
YEAR = "year_"  # before the id of a question that is the Trends screen's
TOTAL, OVER, NO_CATEGORY_PICK = "total", "over", "no_category"  # what can be opened
NAMED = 3  # categories in the sentence that says what differs the most
COUNTED = ("One thing looks", "Two things look", "Three things look", "Four things look")
Said = list[str | Fact]


def category_pick(category: Category) -> str:
    return NO_CATEGORY_PICK if category is None else category_question(category)


def store_question(store: str) -> str:
    return f"store_{sha256(store.encode()).hexdigest()[:16]}"


def to_read(question: Question) -> Question:
    """The question with its rows as a person reads them. The id is there only for a button to
    send, and the page never shows it."""
    rows = question.rows_sql
    if rows is not None:
        sent = "" if question.action is None else f"{question.action.column}, "
        rows = (
            f"SELECT posted_on, description, account, {sent}amount FROM ({rows}) AS r"
            " ORDER BY posted_on DESC, description, amount"
        )
    return replace(question, rows_sql=rows)


class _Base:
    """What the letter and everything opened from it share."""

    name = "letter"

    def __init__(self, home: MonthFigures, rows: Callable[[str], ToolResult]) -> None:
        self.home = home
        self.reader: FinanceReader = home.reader
        self._rows = rows
        self.year = YearScreen(home.reader, home.today, rows)
        self.month = home.months[-1]
        self.now = f"{home.today:%B}"

    def run(self, sql: str) -> ToolResult:
        return self._rows(sql)  # not the reader's runner: a year of days is more rows than it gives

    def rows(self, sql: str) -> ToolResult:
        return self._rows(sql)

    def by_now(self) -> Question:
        """Each category this month, and in all full months up to the same day. The day is the last
        one with anything on it, as in `pace`: the newest file may have ended before today."""
        sql = self._to_the_same_day(
            lambda this: (
                f"COALESCE(SUM(spend) FILTER (WHERE {this}), 0) AS this_month,"
                f" COALESCE(SUM(spend) FILTER (WHERE NOT {this}), 0) AS full_months"
            )
        )
        fields = (
            ReadingField(
                "measure",
                f"spending in {self.now}, and in all full months together to the same day",
                "fixed",
            ),
            ReadingField("group_by", "category", "fixed"),
            ReadingField("months", "this one, and up to 12 full ones before it", "fixed"),
        )
        label = f"{self.now} and a usual month up to the same day, by category"
        return Question(BY_NOW, label, Reading(fields, sql))

    def how_often(self) -> Question:
        """How many purchases there were in each category, and what they came to. Refunds are left
        out: they are not one more visit."""
        bought = "spend > 0"
        sql = self._to_the_same_day(
            lambda this: ", ".join(
                f"COUNT(DISTINCT id) FILTER (WHERE {bought} AND {when}) AS {name}_count,"
                f" COALESCE(SUM(spend) FILTER (WHERE {bought} AND {when}), 0) AS {name}_total"
                for name, when in (("this", this), ("full", f"NOT {this}"))
            )
        )
        fields = (
            ReadingField(
                "measure",
                f"purchases and what they came to, in {self.now}, and in all full months together"
                " to the same day",
                "fixed",
            ),
            ReadingField("group_by", "category", "fixed"),
            ReadingField("months", "this one, and up to 12 full ones before it", "fixed"),
        )
        return Question(HOW_OFTEN, "How many purchases, by category", Reading(fields, sql))

    def _to_the_same_day(self, measures: Callable[[str], str]) -> str:
        """`measures` gets what is true of a row of this month, and gives the columns to add up."""
        length = monthrange(int(self.month[:4]), int(self.month[5:]))[1]
        uneven = self.home.uneven
        without = f" AND (category IS NULL OR category <> '{uneven[0]}')" if uneven else ""
        this = f"month = '{self.month}'"
        day = "EXTRACT(DAY FROM posted_on)"
        return (
            f"{full_months_sql(self.home.months[:-1], uneven)},"
            f" stop AS (SELECT MAX({day}) AS day FROM ask.transactions"
            f" WHERE {this} AND spend <> 0{without})"
            f" SELECT category, {measures(this)}"
            f" FROM ask.transactions CROSS JOIN stop WHERE spend <> 0{without} AND ({this}"
            # On the last day of a short month, what a longer one had after it counts too.
            f" OR (month IN (SELECT month FROM full_months) AND ({day} <= stop.day"
            f" OR stop.day = {length}))) GROUP BY category ORDER BY category"
        )

    def yearly(self, wanted: Collection[str] | None = None) -> list[Question]:
        """The Trends screen's questions, all of them or those with these ids. This month's have
        some of the same ids for other months, so these get a name of their own."""
        return [
            replace(to_read(question), id=YEAR + question.id)
            for question in self.year.questions()
            if wanted is None or question.id in wanted
        ]

    def each_month(self, name: str, question: str, answers: Answers) -> list[Block]:
        """The last 12 full months and this one, for what was opened."""
        found = totals(answers.get(YEAR + question))
        if not found:
            return []
        started = min(month for month in found if month is not None)
        shown = [month for month in self.year.months[1:] if month >= started]
        if len(shown) < ENOUGH:
            return []
        points = self.year.points(found, shown)
        return [Lines("Each month", [Line(name, points, YEAR + question)])]


def compared(
    home: MonthFigures, answers: Answers
) -> tuple[int, Decimal, Decimal, list[Part]] | None:
    """(the day, this month, a usual month by then, each category's part of the difference), or None
    if there is too little to compare or the answers don't agree with each other."""
    by_month, by_day = totals(answers[BY_MONTH]), totals(answers[BY_DAY])
    sums = both_sums(answers[BY_NOW])
    if not by_month or by_day is None or sums is None:
        return None
    full = home.full_months(by_month)
    found = home.day_by_day(by_day, full) if len(full) >= ENOUGH else None
    if found is None:
        return None
    day = len(found.so_far)
    spent, usual = found.so_far[-1], found.usual[day - 1]
    usually = usual_amounts({name: pair[1] for name, pair in sums.items()}, len(full))
    parts = [Part(name, pair[0], usually[name]) for name, pair in sums.items()]
    # Each question runs on its own, and an import can come between.
    if (
        sum((part.this for part in parts), Decimal(0)) != spent
        or by_month.get(home.months[-1]) != spent
        or money(sum((part.usual for part in parts), Decimal(0))) != money(usual)
    ):
        return None
    return day, spent, sum(usually.values(), Decimal(0)), parts


class LetterScreen(_Base):
    title = "Letter"

    def questions(self) -> Sequence[Question]:
        return [
            *(to_read(question) for question in self.home.questions()),
            self.by_now(),
            self.how_often(),
            *self.yearly(),
        ]

    def picked(self, pick: str) -> Screen | None:
        if pick == TOTAL:
            return CategoriesLook(self.home, self._rows)
        if pick == OVER:
            return DifferenceLook(self.home, self._rows)
        for category in (None, *self.reader.vocab.categories):
            if category_pick(category) == pick:
                return StoresLook(self.home, self._rows, category)
        return None

    def find(self, question_id: str) -> Question | None:
        return self.home.find(question_id)  # the rows of a deposit it asks about

    # --- what is said ---

    def draw(self, answers: Answers) -> ScreenView:
        today = self.home.today
        headline = f"{today:%A}, {today:%B} {today.day}"
        money_in = self.home.money_in
        waiting = money_in.waiting(answers[MONEY_IN])
        first = next((one for one in waiting or () if not one.unsure), None)
        if first is not None:  # it decides the total, so it comes first (ADR 0049)
            before: Said = [f"Before I add up {self.now}, I need to ask you something."]
            asked: list[Block] = [Paragraph(before, title=True), money_in.block(first)]
            limits = ["No total counts this money until you answer."]
            return ScreenView(headline, "", asked, limits, [money_in.behind(first)])
        by_month = totals(answers[BY_MONTH])
        if by_month is None:
            why: Said = [f"I can't tell how {self.now} is going. The months could not be added up."]
            return ScreenView(headline, "", [Paragraph(why, title=True)])
        if not by_month:
            empty: Said = ["There is nothing to write about yet."]
            blocks: list[Block] = [
                Paragraph(empty, title=True),
                Paragraph(["Import a bank file, and your first letter will be here."]),
            ]
            return ScreenView(headline, "", blocks)
        spent = by_month.get(self.month, Decimal(0))
        title: Said = [
            f"{self.now} has come to ",
            Fact(money(spent), BY_MONTH, pick=TOTAL),
            " so far.",
        ]
        by_category = totals(answers[THIS_MONTH])
        chart = self._chart(by_month, answers)
        found = [
            Paragraph(title, title=True),
            Paragraph(self._usual(by_month, answers)),
            chart,
            self._odd(answers),
            self._aside(by_category, answers),
        ]
        said: list[Block] = [one for one in found if one is not None]
        if waiting is None:
            said.append(Paragraph(["I can't tell whether some money in still needs your answer."]))
        said += [money_in.block(one) for one in waiting or ()]
        # In one place, so that they are easy to move to another page.
        if findings := Findings(self, answers).lines():
            said.append(Lines("What stands out", findings))
        # Last: a signature closes the letter, and this is what it covers.
        if unfiled := self._unfiled(by_category, totals(answers[UNFILED])):
            said.append(unfiled)
        # Also when nothing this month waits: an earlier month can, and signing is confirmed here.
        said.append(QueueLink("See them in Review"))
        behind = [money_in.behind(one) for one in waiting or ()]
        limits = [
            *self._limits(by_month),
            self.home.flags.limit(self.home.flags.block(answers)),
            None if chart is None else self.home.finish_limit(chart),
        ]
        said_of = [limit for limit in limits if limit is not None]
        return ScreenView(headline, "", said, said_of, behind)

    def _chart(self, by_month: Mapping[str | None, Decimal], answers: Answers) -> Buildup | None:
        """The month, day by day. Left out when the answers behind the sentences don't agree."""
        by_day = totals(answers[BY_DAY])
        if by_day is None or compared(self.home, answers) is None:
            return None
        found = self.home.day_by_day(by_day, self.home.full_months(by_month))
        return None if found is None else self.home.buildup(f"{self.now}, day by day", found)

    def _usual(self, by_month: Mapping[str | None, Decimal], answers: Answers) -> Said:
        if len(self.home.full_months(by_month)) < ENOUGH:
            return [
                "I can say what is usual once there are ",
                Fact(str(ENOUGH), BY_MONTH),
                " full months.",
            ]
        found = compared(self.home, answers)
        if found is None:
            if self.month not in by_month:
                return [f"Nothing in {self.now} counts yet."]
            return ["I can't tell how that compares with a usual month right now."]
        day, spent, usual, parts = found
        gap = spent - usual
        by_then = Fact(f"{self.now} {day}", BY_DAY)
        said: Said = [
            "By ",
            by_then,
            ", a usual month had come to ",
            Fact(money(usual), BY_NOW, pick=OVER),
        ]
        if not gap:
            return [*said, ". This one has come to the same."]
        side = "over" if gap > 0 else "under"
        said += [", so this one is ", Fact(f"{money(abs(gap))} {side}", BY_NOW, pick=OVER), "."]
        # Only those that went the same way as the whole. The others held it back.
        same = [part for part in parts if part.gap and (part.gap > 0) == (gap > 0)]
        same.sort(key=lambda part: (-abs(part.gap), part.category or ""))
        for at, part in enumerate(same[:NAMED]):
            name = part.category or "what has no category yet"
            more = Fact(way(part.gap), BY_NOW, pick=category_pick(part.category))
            if at == 0:
                said += [" The largest part is ", Fact(name, BY_NOW), ", ", more, " than usual."]
            elif at == 1:
                said += [" ", Fact(name[0].upper() + name[1:], BY_NOW), " is ", more]
            else:
                said += [", and ", Fact(name, BY_NOW), " is ", more]
        if len(same) > 1:
            said.append(".")
        return said

    def _odd(self, answers: Answers) -> Paragraph | None:
        found = self.home.flags.block(answers)
        if isinstance(found, Figure):
            return Paragraph(["I could not check for odd charges just now."])
        if not isinstance(found, Notices):
            return None
        many = len(found.items)
        start = COUNTED[many - 1] if many <= len(COUNTED) else "Several things look"
        said: Said = []
        for item in found.items:
            said += [
                " " if said else "",
                Fact(item.label, item.question, rows=True),
                ". ",
                Fact(item.detail, item.question),
            ]
        settle = [Way(f"Expected: {item.label}", item.form, item.values) for item in found.items]
        return Paragraph(said, start=f"{start} odd.", ways=settle)

    def _unfiled(
        self,
        by_category: Mapping[str | None, Decimal] | None,
        suggested: Mapping[str | None, Decimal] | None,
    ) -> Paragraph | None:
        if by_category is None:
            return Paragraph([f"I can't tell what still needs a category in {self.now}."])
        if None not in by_category:
            return None
        said: Said = [
            Fact(money(by_category[None]), THIS_MONTH, pick=NO_CATEGORY_PICK),
            f" of {self.now} has no category yet. It is in the total, and in no category's.",
        ]
        # Beside the total and never in place of it, so the total stays one number.
        pencil = sum((v for name, v in (suggested or {}).items() if name is not None), Decimal(0))
        if suggested is None:
            said.append(" I can't tell how much of it I have an idea about.")
        elif pencil:
            said += [" I wrote a category in pencil for ", Fact(money(pencil), UNFILED), " of it."]
        return Paragraph(said, start="I need you for one thing.")

    def _aside(
        self, by_category: Mapping[str | None, Decimal] | None, answers: Answers
    ) -> Paragraph | None:
        """What is in no figure above, where there is any."""
        said: Said = []
        if self.home.uneven and (trips := (by_category or {}).get(UNEVEN)):
            said += [
                f"{UNEVEN} is not in these totals, because one trip can hide everything else. ",
                Fact(money(trips), THIS_MONTH, pick=category_pick(UNEVEN)),
                f" of {self.now} is {UNEVEN}.",
            ]
        answer = answers[LEFT_OUT]
        if answer is None or answer.table is None:
            said.append(" I can't tell which purchases you left out.")
        else:
            ((count, total),) = answer.table.rows
            if int(count or 0):
                many = "1 purchase" if count == "1" else f"{count} purchases"
                left = Fact(f"{many}, {money(Decimal(total or 0))}", LEFT_OUT, rows=True)
                said += [" You left out ", left, ", from any date."]
        return Paragraph(said) if said else None

    def _limits(self, by_month: Mapping[str | None, Decimal]) -> list[str]:
        full = self.home.full_months(by_month)
        limits = [
            f"A usual month is the average of the {len(full)} full months before this one, up to"
            f" the same day. {self.now} is compared from the last day with a purchase on it.",
            "It says what differed, and not why.",
        ]
        if out := self.reader.vocab.left_out:
            limits.append(f"Left out of every total, because you chose to: {', '.join(out)}.")
        limits.append(
            "Pending purchases count. Income and moves between your accounts don't. Money that"
            " came in counts as a refund until it has a category."
        )
        return limits


class Findings:
    """Up to three things the figures show, each with a line of its months. They say what differed.
    Why is something the figures don't hold, so it is never said."""

    def __init__(self, letter: LetterScreen, answers: Answers) -> None:
        self.letter = letter
        self.answers = answers
        self.asked = {
            name.removeprefix(YEAR): answer
            for name, answer in answers.items()
            if name.startswith(YEAR)
        }
        self.found = letter.year.found(self.asked) if BY_MONTH in self.asked else None

    def lines(self) -> list[Line]:
        if self.found is None or len(self.found.full) < ENOUGH:
            return []
        found = (self._most(self.found), self._often(self.found), self._changed(self.found))
        return [line for line in found if line is not None]

    def _total(self, found: YearFound, label: str, note: str) -> Line:
        points = self.letter.year.points(found.by_month, found.shown)
        return Line(label, points, YEAR + BY_MONTH, note)

    def _most(self, found: YearFound) -> Line | None:
        amounts = {month: found.by_month.get(month, Decimal(0)) for month in found.full}
        most = max(amounts, key=lambda month: (amounts[month], month))
        average = sum(amounts.values(), Decimal(0)) / len(amounts)
        if money(amounts[most]) == money(average):
            return None  # every month came to the same
        return self._total(
            found,
            f"{month_name(most)} came to the most",
            f"{money(amounts[most])}, which is {money(amounts[most] - average)} over the average of"
            f" the {len(amounts)} full months before this one.",
        )

    def _often(self, found: YearFound) -> Line | None:
        """Of the category that is furthest from usual: is it more purchases, or dearer ones?"""
        beside = compared(self.letter.home, self.answers)
        answer = self.answers.get(HOW_OFTEN)
        if beside is None or answer is None or answer.table is None:
            return None
        day, _, _, parts = beside
        full = len(self.letter.home.full_months(totals(self.answers[BY_MONTH]) or {}))
        counted = {row[0]: row[1:] for row in answer.table.rows}
        lines = {line.label: line for line in found.lines}
        for part in sorted(parts, key=lambda part: (-abs(part.gap), part.category or "")):
            if part.category not in lines or part.category not in counted or not part.gap:
                continue
            count, total, past_count, past_total = (
                Decimal(str(value or 0)) for value in counted[part.category]
            )
            usually = past_count / full
            if not count or usually < 1:
                continue  # with less than one a month there is no usual size to speak of
            each, was = total / count, past_total / past_count
            by_count, by_size = (count - usually) * was, (each - was) * count
            if abs(by_count) >= abs(by_size):
                how = "more often" if count > usually else "less often"
            else:
                how = "for more each time" if each > was else "for less each time"
            many = "1 purchase" if count == 1 else f"{count} purchases"
            return replace(
                lines[part.category],
                label=f"{part.category}: you bought {how}",
                question=YEAR + category_question(part.category),
                note=f"{many} by {self.letter.now} {day}, and usually {_about(usually)} by then."
                f" {money(each)} each on average, and usually {money(was)}.",
            )
        return None

    def _changed(self, found: YearFound) -> Line | None:
        """Only what `trend.py` finds. With too few months, nothing is said about a trend."""
        if not found.halves:
            return None
        months = f"the last {len(found.halves) // 2} full months"
        unknown = f" I can't tell for {', '.join(found.unknown)}." if found.unknown else ""
        if not found.changed:
            return self._total(
                found,
                "No category has clearly changed",
                f"I compared {months} with as many before them. A small change can be missed."
                f"{unknown}",
            )
        lines = [line for line in found.lines if line.label in found.changed]
        first, *others = lines
        also = f" Also changed: {', '.join(line.label for line in others)}." if others else ""
        return replace(
            first,
            label=f"{first.label} has changed this year",
            question=YEAR + first.question,
            note=f"{first.note}{also}{unknown}",
        )


def _about(count: Decimal) -> str:
    """An average number of purchases: 3, or 3.4."""
    return f"{count:.1f}".removesuffix(".0")


class CategoriesLook(_Base):
    """This month's total, by category. The lines add up to it."""

    title = "Letter: this month by category"

    def questions(self) -> Sequence[Question]:
        reading = FinanceReading(
            "per_group",
            group_by="category",
            months=[self.month],
            excluded_categories=self.home.uneven,
        )
        stated, rows = self.reader.stated(reading), self.reader.rows_sql(reading)
        label = f"Spending in {self.now}, by category"
        filed = to_read(Question(THIS_MONTH, label, stated, rows, LEAVE_OUT))
        pencil = [to_read(q) for q in self.home.questions() if q.id == UNFILED]
        return [filed, *pencil, *self.yearly([BY_MONTH])]

    def draw(self, answers: Answers) -> ScreenView:
        headline = f"{self.now} so far, by category"
        found = totals(answers[THIS_MONTH])
        if found is None:
            return ScreenView(f"{CANT_TELL} what {self.now} is made of", "Try again.", ())
        suggested = totals(answers[UNFILED])
        elsewhere = {None, INCOME, *self.home.uneven, *(self.reader.vocab.left_out or ())}
        pencil = {n: v for n, v in (suggested or {}).items() if n not in elsewhere}
        every = {**dict.fromkeys(sorted(filter(None, pencil)), Decimal(0)), **found}
        ordered = sorted(
            every.items(), key=lambda p: (-p[1], -pencil.get(p[0], Decimal(0)), p[0] or "")
        )
        rows = [
            self._row(name, amount, pencil.get(name), opens=name in found)
            for name, amount in ordered
        ]
        note = f"{money(sum(found.values(), Decimal(0)))} in all"
        note += f"{self.home.aside([self.month])}."
        if pencil:
            note += " What is in pencil is counted once, under what has no category yet."
        summary = "" if suggested is not None else "I can't tell what is in pencil just now."
        listing = Listing(headline, rows, THIS_MONTH, note)
        months = self.each_month("All categories", BY_MONTH, answers)
        return ScreenView(headline, summary, [listing, *months])

    @staticmethod
    def _row(name: Category, filed: Decimal, pencil: Decimal | None, *, opens: bool) -> Row:
        """What is filed, which the lines add up from, and the guess after it, dashed."""
        return Row(
            name or NO_CATEGORY,
            filed,
            money(filed),
            high=None if pencil is None else filed + pencil,
            details=[] if pencil is None else [f"and {money(pencil)} in pencil, not saved yet"],
            pick=category_pick(name) if opens else None,
        )


class DifferenceLook(_Base):
    """Why this month is over or under a usual one by now. The lines add up to the difference."""

    title = "Letter: this month beside a usual one"

    def questions(self) -> Sequence[Question]:
        wanted = {BY_MONTH, BY_DAY}
        asked = [to_read(question) for question in self.home.questions() if question.id in wanted]
        return [*asked, self.by_now()]

    def draw(self, answers: Answers) -> ScreenView:
        found = compared(self.home, answers)
        if found is None:
            why = "There is too little to compare, or the figures changed just now."
            return ScreenView(f"{CANT_TELL} how {self.now} compares", why, ())
        day, spent, usual, parts = found
        gap = spent - usual
        blocks: list[Block] = []
        for up in (gap >= 0, gap < 0):
            side = [part for part in parts if part.gap and (part.gap > 0) == up]
            side.sort(key=lambda part: (-abs(part.gap), part.category or ""))
            if side:
                label = "More than usual" if up else "Less than usual"
                note = f"{way(sum((part.gap for part in side), Decimal(0)))} in all."
                blocks.append(Listing(label, [self._row(p) for p in side], BY_NOW, note))
        side = "over" if gap > 0 else "under"
        headline = f"What makes up the {money(abs(gap))} {side}" if gap else "The same as usual"
        summary = (
            f"{self.now} 1 to {day} came to {money(spent)}. A usual month had come to"
            f" {money(usual)} by then."
        )
        return ScreenView(headline, summary, blocks)

    @staticmethod
    def _row(part: Part) -> Row:
        return Row(
            part.category or NO_CATEGORY,
            abs(part.gap),
            way(part.gap),
            pick=category_pick(part.category),
            details=[f"{money(part.this)}, and usually {money(part.usual)} by then"],
        )


class StoresLook(_Base):
    """One category this month, by store. Each store opens its purchases."""

    def __init__(
        self, home: MonthFigures, rows: Callable[[str], ToolResult], category: Category
    ) -> None:
        super().__init__(home, rows)
        self.category = category
        self.label = f"{category or NO_CATEGORY} in {self.now} so far"
        self.title = f"Letter: {self.label}"

    def _reading(self, store: str | None = None) -> FinanceReading:
        return FinanceReading(
            "per_group" if store is None else "total",
            group_by="merchant" if store is None else None,
            months=[self.month],
            categories=[] if self.category is None else [self.category],
            merchants=[] if store is None else [store],
        )

    def _stated(self, reading: FinanceReading) -> Reading:
        """No typed question can ask for what has no category, so its reading is written here. The
        reader still decides whether there may be an answer at all."""
        stated = self.reader.stated(reading)
        if self.category is not None or stated.sql is None:
            return stated
        fields = tuple(
            replace(field, value="none yet") if field.name == "categories" else field
            for field in stated.fields
        )
        sql = (
            f"SELECT COALESCE(s.store, {STORE_SQL}) AS merchant, SUM(spend) AS total"
            f" FROM {with_stores(self.reader.vocab)}"
            f" WHERE category IS NULL AND month = '{self.month}'"
            " GROUP BY 1 HAVING SUM(spend) <> 0 ORDER BY 1"
        )
        return Reading(fields, sql, stated.missing)

    def _filed_here(self, sql: str | None) -> str | None:
        """The rows of a reading that can't say `no category`, narrowed to those."""
        if sql is None or self.category is not None:
            return sql
        return f"SELECT * FROM ({sql}) AS f WHERE category IS NULL"

    def questions(self) -> Sequence[Question]:
        reading = self._reading()
        rows = self._filed_here(self.reader.rows_sql(reading))
        label = f"{self.label}, by store"
        asked = to_read(Question(BY_STORE, label, self._stated(reading), rows, LEAVE_OUT))
        return [asked, *self.yearly([category_question(self.category)] if self.category else [])]

    def find(self, question_id: str) -> Question | None:
        stores = self.reader.vocab.merchants
        store = next((name for name in stores if store_question(name) == question_id), None)
        return None if store is None else self._behind(store)

    def _behind(self, store: str) -> Question:
        reading = self._reading(store)
        rows = self._filed_here(self.reader.rows_sql(reading))
        label = f"{store.upper()} in {self.now} so far"
        stated = self.reader.stated(reading)
        if self.category is None:  # its total can't be asked for, only its rows
            stated = replace(stated, sql=rows)
        return to_read(Question(store_question(store), label, stated, rows, LEAVE_OUT))

    def draw(self, answers: Answers) -> ScreenView:
        found = totals(answers[BY_STORE])
        if found is None:
            return ScreenView(f"{CANT_TELL} which stores these are", "Try again.", ())
        if not found:
            return ScreenView(self.label, f"Nothing counts for this in {self.now}.", ())
        known = self.reader.vocab.merchants
        ordered = sorted(found.items(), key=lambda pair: (-pair[1], pair[0] or ""))
        rows = [
            Row(
                (store or "").upper(),
                amount,
                money(amount),
                question=store_question(store) if store in known else None,
            )
            for store, amount in ordered
        ]
        note = f"{money(sum(found.values(), Decimal(0)))} in all."
        behind = [self._behind(store) for store in found if store in known]
        blocks: list[Block] = [Listing(self.label, rows, BY_STORE, note)]
        if self.category is not None:
            blocks += self.each_month(self.category, category_question(self.category), answers)
        return ScreenView(self.label, "", blocks, (), behind)
