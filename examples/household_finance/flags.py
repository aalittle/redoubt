"""What the letter says of the charges worth a second look: the questions, and the words.

`unusual.py` has the two rules. The SQL only brings the rows that could matter, so that a year of
purchases stays under the limit on rows. It decides nothing.
"""

from collections.abc import Callable
from datetime import date
from decimal import Decimal

from household_finance.left_out import LEAVE_OUT
from household_finance.reading import FinanceReader, months_back, with_stores
from household_finance.stores import STORE_SQL
from household_finance.unusual import (
    CLOSE,
    DOUBLE,
    RISE,
    SAME_BEFORE,
    Charge,
    Expected,
    Flag,
    double_charges,
    price_rises,
    store_of,
    unexpected,
)
from redoubt.reading import Reading, ReadingField
from redoubt.surface import Answers, Block, Figure, Notice, Notices, Question
from redoubt.tools import ToolResult

TWICE, MONTHLY, EXPECTED = "same_amount", "monthly_charges", "expected"
HABIT_FROM = 12  # months looked through for the same thing happening before
# Three charges before a rise in the month before this one, and one month more, for a store that
# charges late in the month.
RISE_FROM = 6
# Characters of store names to put in a query, which may have 20,000 in all. With more, a rise at a
# store with two names can be missed, and the check still works for the others.
NAMES = 15_000
CHARGES = "ask.charges"  # one row for each of the bank's, split or not
LABEL = "Worth a second look"
CANT_TELL = "Can't tell"


def _money(amount: Decimal) -> str:
    return f"${amount:,.2f}"


def _day(day: date) -> str:
    return f"{day:%B} {day.day}"


def _fixed(sql: str, **fields: str) -> Reading:
    return Reading(tuple(ReadingField(name, said, "fixed") for name, said in fields.items()), sql)


class Flags:
    def __init__(self, reader: FinanceReader, today: date) -> None:
        self.reader = reader
        self.today = today
        self.since = (today.replace(day=1) - CLOSE).replace(day=1)  # the 1st of last month

    def questions(self) -> list[Question]:
        since = f"since {_day(self.since)}"
        year = self._months(HABIT_FROM)
        twice = (
            "WITH charges AS (SELECT id, posted_on, description, account, status, spend"
            f" FROM ask.charges WHERE spend <> 0 AND month IN ({year})),"
            " near AS (SELECT DISTINCT a.account, a.spend FROM charges a JOIN charges b"
            " ON b.account = a.account AND b.spend = a.spend AND b.id <> a.id"
            f" AND b.posted_on BETWEEN a.posted_on AND a.posted_on + {CLOSE.days}"
            f" WHERE a.spend > 0 AND b.posted_on >= DATE '{self.since}')"
            " SELECT c.posted_on, c.description, c.account, c.status, c.id, c.spend AS amount"
            " FROM charges c JOIN near ON near.account = c.account AND near.spend = ABS(c.spend)"
            " ORDER BY c.posted_on DESC, c.description"
        )
        few = f"BETWEEN {SAME_BEFORE + 1} AND {2 * RISE_FROM}"
        monthly = (
            "WITH charges AS (SELECT posted_on, description, account, status, spend,"
            f" id, COALESCE(s.store, {STORE_SQL}) AS store"
            f" FROM {with_stores(self.reader.vocab, NAMES, CHARGES)}"
            f" WHERE spend > 0 AND month IN ({self._months(RISE_FROM)}))"
            " SELECT posted_on, description, account, status, id, spend AS amount FROM charges"
            f" WHERE store IN (SELECT store FROM charges GROUP BY store HAVING COUNT(*) {few})"
            " ORDER BY posted_on DESC, description"
        )
        expected = "SELECT flag, store, low, high FROM ask.expected_charges ORDER BY 1, 2, 3"
        return [
            Question(
                TWICE,
                "Charges of the same amount within 3 days, and others like them",
                _fixed(
                    twice,
                    measure="charges and refunds, one by one",
                    amounts=f"those charged twice within {CLOSE.days} days, {since}",
                    months=f"the last {HABIT_FROM}, to see whether it is usual there",
                ),
                twice,
                LEAVE_OUT,
            ),
            Question(
                MONTHLY,
                "Charges at stores that charge about once a month",
                _fixed(
                    monthly,
                    measure="charges, one by one",
                    stores=f"those with {SAME_BEFORE + 1} to {2 * RISE_FROM} charges",
                    months=f"the last {RISE_FROM}",
                ),
                monthly,
                LEAVE_OUT,
            ),
            Question(
                EXPECTED,
                "Charges marked as expected",
                _fixed(expected, measure="what was approved as expected"),
                expected,
            ),
        ]

    def _months(self, count: int) -> str:
        return ", ".join(f"'{month}'" for month in months_back(self.today, count))

    def block(self, answers: Answers) -> Block | None:
        """What was found, or None if there is nothing. An answer that is missing is never taken
        for nothing found."""
        for question in (TWICE, MONTHLY, EXPECTED):
            if (answer := answers[question]) is None or answer.table is None:
                return Figure(LABEL, CANT_TELL, question)
        name = store_of(self.reader.vocab.merchants)
        found = [
            *double_charges(_charges(answers[TWICE], name), self.since),
            *price_rises(_charges(answers[MONTHLY], name), self.since),
        ]
        left = unexpected(found, _expected(answers[EXPECTED]), name)
        if not left:
            return None
        return Notices(LABEL, [_notice(flag) for flag in left], "A flag changes no total.")

    def limit(self, block: Block | None) -> str:
        checks = (
            f"Charges since {_day(self.since)} are checked for two things: the same amount twice"
            f" at one store within {CLOSE.days} days, and a steady monthly charge that went up."
        )
        if isinstance(block, Figure):
            return f"{checks} That could not be done just now."
        return f"{checks} {'Nothing was found.' if block is None else 'Nothing else is.'}"


def _charges(answer: ToolResult | None, name: Callable[[str], str]) -> list[Charge]:
    if answer is None or answer.table is None:
        return []
    return [
        Charge(
            date.fromisoformat(posted_on or ""),
            name(description or ""),
            account or "",
            Decimal(amount or 0),
            status == "pending",
        )
        for posted_on, description, account, status, _, amount in answer.table.rows
    ]


def _expected(answer: ToolResult | None) -> list[Expected]:
    if answer is None or answer.table is None:
        return []
    return [
        Expected(flag or "", store or "", Decimal(low or 0), Decimal(high or 0))
        for flag, store, low, high in answer.table.rows
    ]


def _notice(flag: Flag) -> Notice:
    store, amount = flag.store.upper(), _money(flag.amount)
    if flag.kind == RISE and flag.before is not None:
        more = flag.amount - flag.before
        label = f"{store} went up by {_money(more)} a month"
        detail = (
            f"From {_money(flag.before)} to {amount} on {_day(flag.charges[0].on)}."
            f" That is {_money(more * 12)} more over a year."
        )
    else:
        times = {2: "twice"}.get(len(flag.charges), f"{len(flag.charges)} times")
        label = f"{store} charged {amount} {times}"
        days = sorted({charge.on for charge in flag.charges})
        if len(days) == 1:
            on = f"{'Both' if len(flag.charges) == 2 else 'All'} on {_day(days[0])}"
        else:
            on = f"On {', '.join(_day(day) for day in days[:-1])} and {_day(days[-1])}"
        detail = f"{on}, to {flag.charges[0].account}. No refund of that amount has come."
        if any(charge.pending for charge in flag.charges):
            detail += " One is still pending, so it may be one charge listed twice."
    return Notice(
        label,
        detail,
        TWICE if flag.kind == DOUBLE else MONTHLY,
        action="This is expected",
        form="expect_charge",
        values={
            "store": flag.store,
            "flag": flag.kind,
            "cents": str(int(flag.amount * 100)),
            "expected": "yes",
        },
    )
