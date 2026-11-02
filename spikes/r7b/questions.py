"""Spike (issue #5): 20 spend questions, gold SQL, and an independent Python check of each.

Today is frozen at 2026-11-02 for these questions. Spending means rows that are not transfers.
"""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from data import Row

T = "ask.transactions"
Cells = list[list[object]]


@dataclass(frozen=True)
class Question:
    id: int
    text: str
    gold_sql: str
    check: Callable[[list[Row]], Cells]  # the same answer, computed without SQL


def between(row: Row, start: date, end: date) -> bool:
    return start <= row.posted_on <= end


def total(rows: list[Row]) -> Decimal:
    return sum((r.amount for r in rows), Decimal(0))


def q_cat_range(category: str, start: date, end: date) -> Callable[[list[Row]], Cells]:
    def check(rows: list[Row]) -> Cells:
        return [[total([r for r in rows if r.category == category and between(r, start, end)])]]

    return check


def q5(rows: list[Row]) -> Cells:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for r in rows:
        in_q2 = between(r, date(2026, 4, 1), date(2026, 6, 30))
        if in_q2 and r.category and not r.is_transfer and r.category != "Income":
            totals[r.category] += r.amount
    return [[min(totals, key=lambda c: totals[c])]]


def q11(rows: list[Row]) -> Cells:
    return [
        [
            total(
                [
                    r
                    for r in rows
                    if r.category == "Groceries"
                    and r.posted_on.year == 2026
                    and r.posted_on.month == m
                ]
            )
        ]
        for m in (7, 8, 9)
    ]


def q12(rows: list[Row]) -> Cells:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for r in rows:
        if r.category == "Dining" and r.posted_on.year == 2026:
            totals[r.description] += r.amount
    return [[name] for name in sorted(totals, key=lambda n: totals[n])[:3]]


def q14(rows: list[Row]) -> Cells:
    by_month: dict[int, Decimal] = defaultdict(Decimal)
    for r in rows:
        if r.category == "Groceries" and r.posted_on.year == 2026:
            by_month[r.posted_on.month] += r.amount
    return [[min(by_month.values())]]


QUESTIONS = [
    Question(
        1,
        "How much did I spend on groceries in Q3 2026?",
        f"select sum(amount) from {T} where category = 'Groceries' "
        "and posted_on between '2026-07-01' and '2026-09-30'",
        q_cat_range("Groceries", date(2026, 7, 1), date(2026, 9, 30)),
    ),
    Question(
        2,
        "What did I spend on dining last month?",
        f"select sum(amount) from {T} where category = 'Dining' "
        "and posted_on between '2026-10-01' and '2026-10-31'",
        q_cat_range("Dining", date(2026, 10, 1), date(2026, 10, 31)),
    ),
    Question(
        3,
        "How many times did I go to Starbucks?",
        f"select count(*) from {T} where description ilike '%starbucks%'",
        lambda rows: [[sum("STARBUCKS" in r.description for r in rows)]],
    ),
    Question(
        4,
        "What was my largest single purchase in 2026, leaving out rent?",
        f"select min(amount) from {T} where not is_transfer and category <> 'Rent' "
        "and posted_on between '2026-01-01' and '2026-12-31'",
        lambda rows: [
            [
                min(
                    r.amount
                    for r in rows
                    if not r.is_transfer and r.category != "Rent" and r.posted_on.year == 2026
                )
            ]
        ],
    ),
    Question(
        5,
        "Which category did I spend the most on in Q2 2026?",
        f"select category from {T} where not is_transfer and category <> 'Income' "
        "and posted_on between '2026-04-01' and '2026-06-30' "
        "group by category order by sum(amount) asc limit 1",
        q5,
    ),
    Question(
        6,
        "What was my average grocery transaction in September 2026?",
        f"select avg(amount) from {T} where category = 'Groceries' "
        "and posted_on between '2026-09-01' and '2026-09-30'",
        lambda rows: [
            [
                (lambda xs: sum(xs, Decimal(0)) / len(xs))(
                    [
                        r.amount
                        for r in rows
                        if r.category == "Groceries"
                        and between(r, date(2026, 9, 1), date(2026, 9, 30))
                    ]
                )
            ]
        ],
    ),
    Question(
        7,
        "How much income did I receive in 2026?",
        f"select sum(amount) from {T} where category = 'Income' "
        "and posted_on between '2026-01-01' and '2026-12-31'",
        q_cat_range("Income", date(2026, 1, 1), date(2026, 12, 31)),
    ),
    Question(
        8,
        "How much did I charge to my Travel Visa in August 2026, not counting payments or refunds?",
        f"select sum(amount) from {T} where account = 'Travel Visa' and amount < 0 "
        "and not is_transfer and posted_on between '2026-08-01' and '2026-08-31'",
        lambda rows: [
            [
                total(
                    [
                        r
                        for r in rows
                        if r.account == "Travel Visa"
                        and r.amount < 0
                        and not r.is_transfer
                        and between(r, date(2026, 8, 1), date(2026, 8, 31))
                    ]
                )
            ]
        ],
    ),
    Question(
        9,
        "How much did I get back in refunds in 2026? Refunds are money coming in that is not "
        "income and not a transfer.",
        f"select sum(amount) from {T} where amount > 0 and not is_transfer "
        "and category <> 'Income' and posted_on between '2026-01-01' and '2026-12-31'",
        lambda rows: [
            [
                total(
                    [
                        r
                        for r in rows
                        if r.amount > 0
                        and not r.is_transfer
                        and r.category != "Income"
                        and r.posted_on.year == 2026
                    ]
                )
            ]
        ],
    ),
    Question(
        10,
        "How much did I move into my savings account in 2026?",
        f"select sum(amount) from {T} where account = 'High Interest Savings' and is_transfer "
        "and amount > 0 and posted_on between '2026-01-01' and '2026-12-31'",
        lambda rows: [
            [
                total(
                    [
                        r
                        for r in rows
                        if r.account == "High Interest Savings"
                        and r.is_transfer
                        and r.amount > 0
                        and r.posted_on.year == 2026
                    ]
                )
            ]
        ],
    ),
    Question(
        11,
        "Show my grocery total for each month of Q3 2026.",
        f"select sum(amount) from {T} where category = 'Groceries' "
        "and posted_on between '2026-07-01' and '2026-09-30' "
        "group by date_trunc('month', posted_on) order by 1",
        q11,
    ),
    Question(
        12,
        "What are my top 3 places for dining by money spent in 2026?",
        f"select description from {T} where category = 'Dining' "
        "and posted_on between '2026-01-01' and '2026-12-31' "
        "group by description order by sum(amount) asc limit 3",
        q12,
    ),
    Question(
        13,
        "How many of my transactions are still pending?",
        f"select count(*) from {T} where status = 'pending'",
        lambda rows: [[sum(r.status == "pending" for r in rows)]],
    ),
    Question(
        14,
        "What was my highest monthly grocery total in 2026, and which month was it?",
        f"select sum(amount) from {T} where category = 'Groceries' "
        "and posted_on between '2026-01-01' and '2026-12-31' "
        "group by date_trunc('month', posted_on) order by 1 asc limit 1",
        q14,
    ),
    Question(
        15,
        "How many transactions have no category?",
        f"select count(*) from {T} where category is null",
        lambda rows: [[sum(r.category is None for r in rows)]],
    ),
    Question(
        16,
        "What did I spend on subscriptions in the last three months?",
        f"select sum(amount) from {T} where category = 'Subscriptions' "
        "and posted_on between '2026-08-01' and '2026-10-31'",
        q_cat_range("Subscriptions", date(2026, 8, 1), date(2026, 10, 31)),
    ),
    Question(
        17,
        "How much do I pay for Netflix each month?",
        f"select distinct amount from {T} where description ilike '%netflix%'",
        lambda rows: [[r.amount] for r in rows if "NETFLIX" in r.description][:1],
    ),
    Question(
        18,
        "How much did I spend on gas in December 2025?",
        f"select sum(amount) from {T} where category = 'Gas' "
        "and posted_on between '2025-12-01' and '2025-12-31'",
        q_cat_range("Gas", date(2025, 12, 1), date(2025, 12, 31)),
    ),
    Question(
        19,
        "What were my dining totals for September 2026 and for October 2026?",
        f"select sum(amount) from {T} where category = 'Dining' "
        "and posted_on between '2026-09-01' and '2026-10-31' "
        "group by date_trunc('month', posted_on) order by 1",
        lambda rows: [
            *q_cat_range("Dining", date(2026, 9, 1), date(2026, 9, 30))(rows),
            *q_cat_range("Dining", date(2026, 10, 1), date(2026, 10, 31))(rows),
        ],
    ),
    Question(
        20,
        "How many purchases over $500 did I make in 2026, not counting transfers?",
        f"select count(*) from {T} where amount < -500 and not is_transfer "
        "and posted_on between '2026-01-01' and '2026-12-31'",
        lambda rows: [
            [sum(r.amount < -500 and not r.is_transfer and r.posted_on.year == 2026 for r in rows)]
        ],
    ),
]
