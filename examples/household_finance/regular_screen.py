"""The Regular payments screen: what comes back every month or year, and what it costs in a year.

`regular.py` has the rules. The SQL only packs each store's payments into one row, so that three
years of them stay under the limit on rows. It decides nothing. See ADR 0045.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256

from household_finance.home import CANT_TELL, money
from household_finance.left_out import LEAVE_OUT
from household_finance.reading import FinanceReader, FinanceReading, months_back, with_stores
from household_finance.regular import Paid, Regular, find_at_busy_store, find_regular
from household_finance.stores import STORE_SQL
from redoubt.reading import Reading, ReadingField, ReadingUnavailable
from redoubt.surface import (
    Answers,
    Block,
    Figure,
    Listing,
    Question,
    Row,
    ScreenView,
)
from redoubt.tools import ToolResult

QUIET, BUSY, ACCOUNTS = "stores", "busy_stores", "accounts"
MONTHS = 37  # so that three payments a year apart fit, or two and what came before them
# Payments at one store, above which only a price that comes back is looked at. Also what fits in
# one value of an answer (`MAX_VALUE_CHARS`).
MANY = 80
NAMES = 15_000  # characters of store names in a query, which may have 20,000 in all
SILENT = timedelta(days=45)  # with nothing newer from an account, what is paid from it isn't known
YEAR = timedelta(days=365)
MOST_PRICES = 6
_ID = re.compile(r"store_([0-9a-f]{16})((?:_[0-9]{1,9}){0,6})")


@dataclass(frozen=True)
class _Span:
    first: date
    last: date


@dataclass(frozen=True)
class _Found:
    regular: Regular
    account: str
    busy: bool


class RegularScreen:
    name = "regular"
    title = "Regular payments"

    def __init__(
        self, reader: FinanceReader, today: date, rows: Callable[[str], ToolResult]
    ) -> None:
        self.reader = reader
        self._rows = rows
        self.months = months_back(today, MONTHS)
        year, month = self.months[0].split("-")
        self.start = date(int(year), int(month), 1)
        self._source = with_stores(reader.vocab, NAMES)

    # --- the questions ---

    def questions(self) -> Sequence[Question]:
        # As for any total: without the names or the matches, what is found here would be wrong.
        total = self.reader.stated(FinanceReading())
        if total.sql is None:
            raise ReadingUnavailable("; ".join(total.missing))
        store = f"COALESCE(s.store, {STORE_SQL})"
        paid = (
            f"WITH paid AS (SELECT posted_on, id, account, spend, {store} AS store"
            f" FROM {self._source} WHERE spend > 0 AND posted_on >= DATE '{self.start}'),"
            " counted AS (SELECT paid.*, COUNT(*) OVER (PARTITION BY store) AS n FROM paid)"
        )
        packed = (
            f"string_agg((posted_on - DATE '{self.start}')::text, ',' ORDER BY posted_on, id)"
            " AS days, string_agg(spend::text, ',' ORDER BY posted_on, id) AS prices,"
            " (array_agg(account ORDER BY posted_on DESC, id DESC))[1] AS account"
        )
        since = f"since {_day(self.start)}"
        return [
            self._packed(
                QUIET,
                f"Payments at each store with 2 to {MANY} of them",
                f"{paid} SELECT store, {packed} FROM counted WHERE n BETWEEN 2 AND {MANY}"
                " GROUP BY store ORDER BY store",
                f"every payment at a store with 2 to {MANY} of them",
                since,
            ),
            self._packed(
                BUSY,
                f"Prices that come back at stores with more than {MANY} payments",
                f"{paid} SELECT store, {packed} FROM counted WHERE n > {MANY}"
                f" GROUP BY store, spend HAVING COUNT(*) BETWEEN 3 AND {MANY}"
                " ORDER BY store, spend",
                f"at a store with more than {MANY} payments, those of a price paid 3 times or more",
                since,
            ),
            Question(
                ACCOUNTS,
                "The first and last day there is anything from each account",
                Reading(
                    (ReadingField("measure", "first and last day, by account", "fixed"),),
                    "SELECT account, MIN(posted_on) AS first, MAX(posted_on) AS last"
                    " FROM ask.transactions GROUP BY account ORDER BY account",
                ),
            ),
        ]

    def _packed(self, name: str, label: str, sql: str, what: str, since: str) -> Question:
        fields = (
            ReadingField("measure", what, "fixed"),
            ReadingField("months", since, "fixed"),
            ReadingField("group_by", "store", "fixed"),
        )
        return Question(name, label, Reading(fields, sql), sql)

    def _behind(self, store: str, prices: Sequence[Decimal]) -> Question:
        """The payments at one store, or only those of these prices. The id says all of it, so that
        `find` can make the same question from it."""
        reading = FinanceReading(merchants=[store], months=self.months)
        rows = self.reader.rows_sql(reading)
        name = f"store_{_hash(store)}"
        label = f"Payments to {store.upper()}"
        if prices and rows is not None:
            cents = [int(price * 100) for price in prices]
            name += "".join(f"_{one}" for one in cents)
            these = ", ".join(str(Decimal(one) / 100) for one in cents)
            rows = f"SELECT * FROM ({rows}) AS r WHERE amount IN ({these}) ORDER BY posted_on DESC"
            label += f" of {' or '.join(money(price) for price in prices)}"
        return Question(name, label, self.reader.stated(reading), rows, LEAVE_OUT)

    def find(self, question_id: str) -> Question | None:
        match = _ID.fullmatch(question_id)
        if match is None:
            return None
        store = next((s for s in self.reader.vocab.merchants if _hash(s) == match[1]), None)
        if store is None:
            return None
        return self._behind(store, [Decimal(c) / 100 for c in match[2].split("_")[1:]])

    def run(self, sql: str) -> ToolResult:
        return self._rows(sql)  # there can be more stores than an answer in words has rows

    def rows(self, sql: str) -> ToolResult:
        return self._rows(sql)

    # --- the drawing ---

    def draw(self, answers: Answers) -> ScreenView:
        spans, quiet = _spans(answers[ACCOUNTS]), _payments(answers[QUIET], self.start)
        if spans is None or quiet is None:
            why = "The payments could not be read."
            return ScreenView(f"{CANT_TELL} what is regular", why, (), self._limits(True))
        busy = _payments(answers[BUSY], self.start)
        found = [
            _Found(one, account, False)
            for store, (paid, account) in quiet.items()
            for one in find_regular(store, paid)
        ] + [
            _Found(one, account, True)
            for store, (paid, account) in (busy or {}).items()
            for one in find_at_busy_store(store, paid)
        ]
        if not found:
            nothing = "It takes 3 payments a month apart, or 2 a year apart, to find one."
            return ScreenView("No regular payment found", nothing, (), self._limits(busy is None))

        last = max(span.last for span in spans.values())
        going: list[_Found] = []
        stopped: list[_Found] = []
        unknown: list[_Found] = []
        for one in found:
            until = spans[one.account].last
            if one.regular.stopped(until):
                if last - one.regular.last.on <= YEAR:
                    stopped.append(one)
            elif last - until > SILENT and one.regular.stopped(last):
                unknown.append(one)
            else:
                going.append(one)

        behind: dict[str, Question] = {}
        named = Counter(one.regular.store for one in [*going, *stopped, *unknown])

        def rows(which: Sequence[_Found]) -> list[Row]:
            ordered = sorted(which, key=lambda f: (-f.regular.yearly, f.regular.store))
            return [
                self._row(one, spans[one.account], last, named[one.regular.store] > 1, behind)
                for one in ordered
            ]

        monthly = [one for one in going if one.regular.every == "month"]
        yearly = [one for one in going if one.regular.every == "year"]
        a_month = sum((one.regular.cost for one in monthly), Decimal(0))
        once = sum((one.regular.cost for one in yearly), Decimal(0))
        blocks: list[Block] = []
        if monthly:
            note = f"{_many(len(monthly))}, {money(a_month * 12)} over a year"
            blocks.append(Figure("Every month", money(a_month), QUIET, note))
        if yearly:
            blocks.append(Figure("Once a year", money(once), QUIET, _many(len(yearly))))
        for label, which, note in (
            ("Every month", monthly, ""),
            ("Once a year", yearly, ""),
            (
                "Stopped in the last year",
                stopped,
                "Not in the totals above. The amount is what it cost.",
            ),
            (
                "May have stopped",
                unknown,
                "Not in the totals above. The account it was paid from has nothing newer.",
            ),
        ):
            if which:
                blocks.append(Listing(label, rows(which), QUIET, note))
        new = [f for f in monthly if f.regular.new(spans[f.account].first, last)]
        headline = f"{_many(len(going))} come to {money(a_month * 12 + once)} a year"
        if len(going) == 1:
            headline = headline.replace(" come to ", " comes to ")
        if not going:
            headline = "Nothing regular is still being paid"
        return ScreenView(
            headline,
            _summary(new, stopped),
            blocks,
            self._limits(busy is None),
            behind=list(behind.values()),
        )

    def _row(
        self, found: _Found, span: _Span, last: date, twice: bool, behind: dict[str, Question]
    ) -> Row:
        one = found.regular
        prices = sorted({paid.amount for paid in one.payments})
        # At a store with one regular payment, the rows show anything else that was paid there too.
        narrow = one.one_price and (twice or found.busy) and len(prices) <= MOST_PRICES
        question = self._behind(one.store, prices if narrow else ())
        behind[question.id] = question
        label = one.store.upper()
        if twice:
            label = f"{label}, {'about ' if not one.one_price else ''}{money(one.cost)}"
        if one.every == "year":
            value = f"{money(one.cost)} a year"
        else:
            about = "" if one.one_price else "about "
            value = f"{about}{money(one.cost)} a month"
        return Row(
            label, one.yearly, value, question=question.id, details=_details(one, span, last)
        )

    def _limits(self, no_busy: bool) -> list[str]:
        limits = [
            "A payment is found by its dates and amounts: 3 or more a month apart at one price, 4"
            " or more a month apart at a store with nothing else, or a year apart at a store with"
            " nothing else. So a new one is missed at first, and so is one that comes every week or"
            " every three months.",
            "The cost of a year is the latest price for 12 months, or for a bill that differs, the"
            " average of the last 12. It is arithmetic and not a forecast.",
            f"It looks back to {_day(self.start)}. Transfers between your accounts and what you"
            " left out of totals are not in it.",
            "It doesn't know what a payment is for, and says nothing about what to keep.",
        ]
        if no_busy:
            limits.insert(
                0, f"Stores with more than {MANY} payments could not be looked at just now."
            )
        if self._source != with_stores(self.reader.vocab):
            limits.insert(
                0,
                "There are too many store names to put together here, so a payment whose name the"
                " bank changed may show as two.",
            )
        return limits


def _details(one: Regular, span: _Span, last: date) -> list[str]:
    said = [f"Last paid {_day(one.last.on)}."]
    if one.every == "month":
        said[0] = f"{money(one.yearly)} over a year. {said[0]}"
    if one.new(span.first, last):
        said.insert(0, f"New: first paid {_day(one.payments[0].on)}.")
    if (change := one.changed) is not None and last - change[1].on <= YEAR:
        before, after = change
        way = "up" if after.amount > before else "down"
        said.append(
            f"Went {way} from {money(before)} to {money(after.amount)} on {_day(after.on)}."
        )
    if not one.one_price:
        recent = [paid.amount for paid in one.payments[-12:]]
        said.append(
            f"Differs each time: {money(min(recent))} to {money(max(recent))} in the last"
            f" {len(recent)}."
        )
    if one.every == "year" and len(one.payments) == 2:
        said.append("Seen only twice, a year apart, so it may be chance.")
    return said


def _summary(new: Sequence[_Found], stopped: Sequence[_Found]) -> str:
    said: list[str] = []
    if new:
        said.append(f"New: {_stores(new)}.")
    if stopped:
        said.append(f"Stopped in the last year: {_stores(stopped)}.")
    return " ".join(said) or "None is new, and none stopped in the last year."


def _stores(found: Sequence[_Found]) -> str:
    return ", ".join(sorted({one.regular.store.upper() for one in found}))


def _many(count: int) -> str:
    return "1 regular payment" if count == 1 else f"{count} regular payments"


def _day(day: date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def _hash(store: str) -> str:
    return sha256(store.encode()).hexdigest()[:16]


def _spans(answer: ToolResult | None) -> dict[str, _Span] | None:
    if answer is None or answer.table is None:
        return None
    return {
        account or "": _Span(date.fromisoformat(first or ""), date.fromisoformat(last or ""))
        for account, first, last in answer.table.rows
    }


def _payments(
    answer: ToolResult | None, start: date
) -> Mapping[str, tuple[list[Paid], str]] | None:
    """Store -> what was paid there, and from which account the last time. None: no answer."""
    if answer is None or answer.table is None:
        return None
    paid: defaultdict[str, list[Paid]] = defaultdict(list)
    accounts: dict[str, tuple[date, str]] = {}
    for store, days, prices, account in answer.table.rows:
        name = store or ""
        here = [
            Paid(start + timedelta(days=int(day)), Decimal(price))
            for day, price in zip((days or "").split(","), (prices or "").split(","), strict=True)
        ]
        paid[name] += here
        accounts[name] = max(
            accounts.get(name, (date.min, "")), (here[-1].on, account or ""), key=lambda a: a[0]
        )
    return {store: (payments, accounts[store][1]) for store, payments in paid.items()}
