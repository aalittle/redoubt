"""What made one month differ from a usual one: by category, then store, then purchase.

Only subtraction and sorting, so each line can be checked by hand, and all of them add up to the
whole difference to the cent. It says what differed. It never says why, or that it is a trend: any
month differs from the average by something. See ADR 0044.
"""

import json
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_FLOOR, Decimal
from hashlib import md5, sha256

from household_finance.home import (
    BY_MONTH,
    CANT_TELL,
    ENOUGH,
    NO_CATEGORY,
    UNEVEN,
    money,
    month_name,
    totals,
)
from household_finance.left_out import LEAVE_OUT
from household_finance.reading import (
    STORE_SQL,
    FinanceReader,
    FinanceReading,
    Vocabulary,
)
from household_finance.splits import SHOWN_NAME
from redoubt.reading import Reading, ReadingField
from redoubt.surface import (
    Answers,
    Block,
    Difference,
    Differences,
    Figure,
    Question,
    ScreenView,
)
from redoubt.tools import ToolResult

EVERY_MONTH, BY_CATEGORY, BY_STORE, LARGEST = "every_month", "by_category", "by_store", "largest"
UNFILED = "no_category"
CENT = Decimal("0.01")
DETAILED = 5  # lines that say what they were made of. The rest are small, and have only their rows
STORES = 3  # named in one line
HASH = 16  # characters of a store name's hash. Two names sharing one is not a real chance
PACKED = 12  # names in a row, so that the row stays under the 1,000 characters a value may have
Category = str | None  # None: no category yet
ByStore = Mapping[Category, Mapping[str, tuple[Decimal, Decimal]]]  # this month, all full months


def category_question(category: str) -> str:
    """Not its place in the list, which moves when a category is added, and the rows would then be
    another one's. Not its name, which can hold anything and goes in an address."""
    return f"category_{sha256(category.encode()).hexdigest()[:16]}"


def usual_amounts(sums: Mapping[Category, Decimal], months: int) -> dict[Category, Decimal]:
    """Each sum's average month, in whole cents that add up to the average of them all.

    Rounded one by one they could miss it by a few cents, and a list that is a cent off its own
    total looks wrong. The cents left over go to those that lost the most in rounding down.
    """
    exact = {name: amount / months for name, amount in sums.items()}
    found = {name: amount.quantize(CENT, ROUND_FLOOR) for name, amount in exact.items()}
    whole = (sum(sums.values(), Decimal(0)) / months).quantize(CENT)
    left = int((whole - sum(found.values(), Decimal(0))) / CENT)
    by_loss = sorted(exact, key=lambda name: (found[name] - exact[name], name or ""))
    for name in by_loss[:left]:
        found[name] += CENT
    return found


def full_months_sql(months: Sequence[str], uneven: Sequence[str]) -> str:
    """The start of a query that knows the `full_months`, worked out as in `home.py`: those after
    the first month there is. `months` is oldest first, without the one not over yet."""
    without = f" AND (category IS NULL OR category <> '{uneven[0]}')" if uneven else ""
    names = ", ".join(f"'{month}'" for month in months)
    values = ", ".join(f"('{month}')" for month in months[1:])
    return (
        "WITH began AS (SELECT MIN(month) AS month FROM ask.transactions"
        f" WHERE month IN ({names}){without}),"
        f" full_months AS (SELECT m.month FROM (VALUES {values}) AS m(month)"
        " JOIN began ON m.month > began.month)"
    )


@dataclass(frozen=True)
class Part:
    category: Category
    this: Decimal
    usual: Decimal

    @property
    def gap(self) -> Decimal:
        return self.this - self.usual


class ExplainScreen:
    """The closer look at one month, opened from the Trends screen."""

    name = "explain"

    def __init__(
        self,
        reader: FinanceReader,
        rows: Callable[[str], ToolResult],
        month: str,
        months: Sequence[str],  # the Trends screen's, oldest first, without the one not over yet
        categories: Sequence[str],
    ) -> None:
        self.reader = reader
        self._rows = rows
        self.month = month
        self.months = list(months)
        self.categories = categories
        self.title = f"Trends: {month_name(month)}"
        self.uneven = [UNEVEN] if UNEVEN in reader.vocab.categories else []
        self._full = full_months_sql(self.months, self.uneven)

    # --- what is asked ---

    def questions(self) -> Sequence[Question]:
        by_month = FinanceReading(
            "per_period", group_by="month", months=self.months, excluded_categories=self.uneven
        )
        asked = [self._question(BY_MONTH, "Spending in each month", by_month)]
        if self.uneven:
            every = FinanceReading("per_period", group_by="month", months=self.months)
            label = f"Spending in each month, {UNEVEN} included"
            asked.append(self._question(EVERY_MONTH, label, every))
        return [*asked, self._by_category(), self._by_store(), self._largest()]

    def _question(self, name: str, label: str, reading: FinanceReading) -> Question:
        rows = self.reader.rows_sql(reading)
        return Question(name, label, self.reader.stated(reading), rows, LEAVE_OUT)

    def _fixed(self, name: str, label: str, sql: str, **fields: str) -> Question:
        """A question no typed one can ask, so its reading is written here."""
        said = tuple(ReadingField(field, value, "fixed") for field, value in fields.items())
        rows = self.reader.rows_sql(FinanceReading(months=[self.month]))
        return Question(name, label, Reading(said, sql), rows, LEAVE_OUT)

    @property
    def _sums(self) -> str:
        this = f"COALESCE(SUM(spend) FILTER (WHERE month = '{self.month}'), 0)"
        return f"{this} AS this_month, SUM(spend) AS all_months"

    def _by_category(self) -> Question:
        sql = (
            f"{self._full} SELECT category, {self._sums} FROM ask.transactions"
            " WHERE spend <> 0 AND month IN (SELECT month FROM full_months)"
            " GROUP BY category ORDER BY category"
        )
        return self._fixed(
            BY_CATEGORY,
            f"{month_name(self.month)} and all full months, by category",
            sql,
            measure=f"spending in {month_name(self.month)}, and in all full months together",
            group_by="category",
            months=self._span(),
        )

    def _by_store(self) -> Question:
        """Every way a store's name is written, and what was paid under it. Which of them are one
        store is put together in `by_store`, because a query has no room for a long list of names
        (#189). Each name is a hash, and many are packed in a row, to stay under the limits on
        rows and on the length of a value."""
        sql = (
            f"{self._full}, names AS (SELECT category, {STORE_SQL} AS name, {self._sums}"
            " FROM ask.transactions"
            " WHERE spend <> 0 AND month IN (SELECT month FROM full_months) GROUP BY 1, 2),"
            " placed AS (SELECT *, ROW_NUMBER() OVER (PARTITION BY category ORDER BY name) - 1"
            " AS place FROM names)"
            f" SELECT category, json_agg(json_build_array(left(md5(name), {HASH}), this_month,"
            " all_months) ORDER BY place)::text AS name_this_month_and_all_months"
            f" FROM placed GROUP BY category, place / {PACKED} ORDER BY category, MIN(place)"
        )
        return self._fixed(
            BY_STORE,
            f"What was paid under each store name, in {month_name(self.month)} and usually",
            sql,
            measure=f"spending in {month_name(self.month)}, and in all full months together",
            group_by="category and store name. Names of one store are added up afterwards, and the"
            f" {STORES} stores that differ the most in each category are shown",
            months=self._span(),
        )

    def _largest(self) -> Question:
        sql = (
            "SELECT DISTINCT ON (category) category, description, posted_on, spend"
            f" FROM ask.transactions WHERE month = '{self.month}' AND spend > 0"
            " ORDER BY category, spend DESC, posted_on, id"
        )
        return self._fixed(
            LARGEST,
            f"The largest purchase in each category in {month_name(self.month)}",
            sql,
            measure="the largest purchase",
            group_by="category",
            months=month_name(self.month),
        )

    def _span(self) -> str:
        first, last = month_name(self.months[1]), month_name(self.months[-1])
        return f"the full ones, {first} to {last}. The first month there is doesn't count"

    def find(self, question_id: str) -> Question | None:
        """The purchases of one line. Each is only asked for when it is opened."""
        if question_id == UNFILED:
            return self._behind(None)
        named = (name for name in self.categories if category_question(name) == question_id)
        category = next(named, None)
        return None if category is None else self._behind(category)

    def _behind(self, category: Category) -> Question:
        label = f"{category or NO_CATEGORY} in {month_name(self.month)}"
        if category is not None:
            reading = FinanceReading("total", months=[self.month], categories=[category])
            return self._question(category_question(category), label, reading)
        where = f"FROM ask.transactions WHERE category IS NULL AND month = '{self.month}'"
        fields = (
            ReadingField("measure", "purchases and refunds with no category yet", "fixed"),
            ReadingField("months", month_name(self.month), "fixed"),
        )
        rows = (
            f"SELECT posted_on, {SHOWN_NAME}, suggested_category, account, id, spend AS amount"
            f" {where} AND spend <> 0 ORDER BY posted_on DESC, description, amount"
        )
        reading = Reading(fields, f"SELECT SUM(spend) AS total {where}")
        return Question(UNFILED, label, reading, rows, LEAVE_OUT)

    def run(self, sql: str) -> ToolResult:
        # The runner for rows: a store in each of many categories is more than the reader's gives.
        return self._rows(sql)

    def rows(self, sql: str) -> ToolResult:
        return self._rows(sql)

    # --- what is said ---

    def draw(self, answers: Answers) -> ScreenView:
        name = month_name(self.month)
        without = totals(answers[BY_MONTH])
        every = totals(answers[EVERY_MONTH]) if self.uneven else without
        sums = both_sums(answers[BY_CATEGORY])
        if without is None or every is None or sums is None:
            why = "The months could not be added up."
            return ScreenView(f"{CANT_TELL} how {name} differs", why, ())
        started = min((month for month in without if month is not None), default=self.month)
        full = [month for month in self.months if month > started]
        if self.month not in full or len(full) < ENOUGH:
            why = (
                f"A usual month needs {ENOUGH} full months of data first. The first month there is"
                " doesn't count, because an import may begin part way through it."
            )
            return ScreenView(f"There is too little to compare {name} with", why, ())

        zero = Decimal(0)
        spent = every.get(self.month, zero)
        in_all = sum((every.get(month, zero) for month in full), zero)
        listed = [sum((pair[at] for pair in sums.values()), zero) for at in (0, 1)]
        if listed != [
            spent,
            in_all,
        ]:  # each question runs on its own, and an import can come between
            why = "The figures changed while they were being added up. Look again."
            return ScreenView(f"{CANT_TELL} how {name} differs", why, ())
        usually = usual_amounts({category: pair[1] for category, pair in sums.items()}, len(full))
        parts = [Part(category, pair[0], usually[category]) for category, pair in sums.items()]
        gap = spent - sum(usually.values(), zero)

        higher = sorted((p for p in parts if p.gap > 0), key=lambda p: (-p.gap, p.category or ""))
        lower = sorted((p for p in parts if p.gap < 0), key=lambda p: (p.gap, p.category or ""))
        sides = [(higher, True), (lower, False)]
        if gap < 0:
            sides.reverse()
        blocks: list[Block] = self._figures(without, spent, gap, full)
        stores = by_store(answers[BY_STORE], self.reader.vocab)
        shown = [(side, up) for side, up in sides if side]
        top = max((abs(part.gap) for part in parts), default=zero)  # one scale for both blocks
        for at, (side, up) in enumerate(shown):
            note = f"{way(sum((p.gap for p in side), zero))} in all."
            if at == len(shown) - 1 and at > 0:
                note = f"{note} Together with those above: {_over(gap)}."
            items = [
                self._line(part, answers, stores, len(full), detailed=place < DETAILED)
                for place, part in enumerate(side)
            ]
            label = "Higher than usual" if up else "Lower than usual"
            blocks.append(Differences(label, items, top, BY_STORE, note))
        return ScreenView(
            f"{name} was {_over(gap)}",
            self._summary(every, full, gap, shown[0][0][0] if shown else None),
            blocks,
            self._limits(answers, stores, full, sums),
            [self._behind(part.category) for part in [*higher, *lower]],
        )

    def _figures(
        self,
        without: Mapping[str | None, Decimal],
        spent: Decimal,
        gap: Decimal,
        full: Sequence[str],
    ) -> list[Block]:
        name = month_name(self.month)
        whole = EVERY_MONTH if self.uneven else BY_MONTH
        span = f"The average, {month_name(full[0])} to {month_name(full[-1])}"
        blocks: list[Block] = [
            Figure(name, money(spent), whole),
            Figure("A usual month", money(spent - gap), whole, span),
        ]
        rest = [without.get(month, Decimal(0)) for month in full]
        usual = (sum(rest, Decimal(0)) / len(full)).quantize(CENT)
        alone = without.get(self.month, Decimal(0))
        if self.uneven and (alone, usual) != (spent, spent - gap):
            note = f"{money(alone)}, and usually {money(usual)}. The letter and the bars count so"
            blocks.append(
                Figure(f"Without {UNEVEN}", _over(alone - usual, "usual"), BY_MONTH, note)
            )
        return blocks

    def _summary(
        self,
        every: Mapping[str | None, Decimal],
        full: Sequence[str],
        gap: Decimal,
        first: Part | None,
    ) -> str:
        """How it sits among the others, so that an ordinary month doesn't read as an alarm."""
        spent = every.get(self.month, Decimal(0))
        others = [every.get(month, Decimal(0)) for month in full if month != self.month]
        up = gap >= 0
        beaten = sum(1 for other in others if (spent > other if up else spent < other))
        side = "Higher" if up else "Lower"
        said = f"{side} than {beaten} of the other {len(others)} full months."
        if first is None:
            return said
        label = first.category or NO_CATEGORY
        return f"{said} The largest difference is {label}: {way(first.gap)}."

    def _line(
        self,
        part: Part,
        answers: Answers,
        by_store: ByStore | None,
        months: int,
        *,
        detailed: bool,
    ) -> Difference:
        name = month_name(self.month)
        details = [f"{money(part.this)} in {name}, and {money(part.usual)} in a usual month."]
        if detailed:
            stores = _stores(by_store, part, months)
            if stores:
                details.append(f"The most by store: {', '.join(stores)}.")
            if part.gap > 0 and (largest := _largest(answers[LARGEST], part.category)):
                details.append(f"The largest purchase: {largest}.")
        question = UNFILED if part.category is None else category_question(part.category)
        label = part.category or NO_CATEGORY
        return Difference(label, abs(part.gap), way(part.gap), question, details)

    def _limits(
        self,
        answers: Answers,
        stores: ByStore | None,
        full: Sequence[str],
        sums: Mapping[Category, tuple[Decimal, Decimal]],
    ) -> list[str]:
        name = month_name(self.month)
        limits = [
            f"A usual month is the average of {len(full)} full months, and {name} is one of them.",
            "This says what differed, and not why. Every month differs from the average by"
            " something, so it is no sign of a trend.",
        ]
        if stores is None or answers[LARGEST] is None:
            limits.append("The stores or the largest purchases could not be read just now.")
        if None in sums and sums[None][1]:
            limits.append(
                "What has no category yet has its own line. Once it is filed, other lines will"
                " change. Money that came in counts as a refund until then, so pay that isn't filed"
                " makes a month look lower."
            )
        if out := self.reader.vocab.left_out:
            limits.append(f"Left out of everything, because you chose to: {', '.join(out)}.")
        if aside := self.reader.left_out(FinanceReading(months=list(full))):
            limits.append(f"No figure counts {aside}. The letter lists them.")
        return limits


def way(gap: Decimal) -> str:
    return f"{money(abs(gap))} {'more' if gap > 0 else 'less'}"


def _over(gap: Decimal, usual: str = "a usual month") -> str:
    if not gap:
        return f"the same as {usual}"
    return f"{money(abs(gap))} {'over' if gap > 0 else 'under'} {usual}"


def both_sums(answer: ToolResult | None) -> dict[Category, tuple[Decimal, Decimal]] | None:
    """{category: (this month, all full months)}, or None if there is no answer."""
    if answer is None or answer.table is None:
        return None
    return {row[0]: (Decimal(row[1] or 0), Decimal(row[2] or 0)) for row in answer.table.rows}


def name_hash(name: str) -> str:
    """As the query writes it. It hides nothing: it is a short stand-in for a long name."""
    return md5(name.encode(), usedforsecurity=False).hexdigest()[:HASH]


def by_store(answer: ToolResult | None, vocab: Vocabulary) -> ByStore | None:
    """What was paid at each store, all its names together. None if it can't be told, and also if a
    name is not known: it came in after the names were read, and its store would be short of it."""
    if answer is None or answer.table is None:
        return None
    stores = {name_hash(name): store for store in vocab.merchants for name in vocab.written(store)}
    found: defaultdict[Category, dict[str, tuple[Decimal, Decimal]]] = defaultdict(dict)
    for category, packed in answer.table.rows:
        for hashed, this, everything in json.loads(packed or "[]", parse_float=Decimal):
            if (store := stores.get(hashed)) is None:
                return None
            before = found[category].get(store, (Decimal(0), Decimal(0)))
            found[category][store] = (before[0] + this, before[1] + everything)
    return found


def _stores(found: ByStore | None, part: Part, months: int) -> list[str]:
    """Of the stores that differ the most, those that went the same way as their category. One that
    went the other way would read as a reason for something it held back."""
    if found is None:
        return []
    gaps = {
        store: (this - everything / months).quantize(CENT)
        for store, (this, everything) in found.get(part.category, {}).items()
    }
    most = sorted(gaps, key=lambda store: (-abs(gaps[store]), store))[:STORES]
    return [
        f"{store.upper()} {way(gaps[store])}"
        for store in most
        if gaps[store] and (gaps[store] > 0) == (part.gap > 0)
    ]


def _largest(answer: ToolResult | None, category: Category) -> str | None:
    if answer is None or answer.table is None:
        return None
    for name, description, posted_on, amount in answer.table.rows:
        if name == category:
            day = date.fromisoformat(posted_on or "")
            return f"{description}, {money(Decimal(amount or 0))} on {day:%B} {day.day}"
    return None
