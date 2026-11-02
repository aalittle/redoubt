"""Spike (issue #18): 10 held-out questions, written and committed before any prompt tuning.

Never use these to tune the prompt or the view. Tuning uses questions.py only. These run once,
at the end. If they fail, a retry needs new held-out questions, not another look at these.

Today is frozen at 2026-11-02. Spending means rows that are not transfers and not income.
"""

from collections import defaultdict
from datetime import date
from decimal import Decimal

from data import Row
from questions import Cells, Question, T, between, total


def is_spending(r: Row) -> bool:
    return not r.is_transfer and r.category != "Income"


def in_2026(r: Row) -> bool:
    return r.posted_on.year == 2026


def h3(rows: list[Row]) -> Cells:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for r in rows:
        if is_spending(r) and in_2026(r) and r.category != "Rent":
            totals[r.description] += r.amount
    return [[min(totals, key=lambda name: totals[name])]]


def h6(rows: list[Row]) -> Cells:
    totals: dict[str | None, Decimal] = defaultdict(Decimal)
    for r in rows:
        if is_spending(r) and between(r, date(2026, 1, 1), date(2026, 3, 31)):
            totals[r.category] += r.amount
    return [[value] for value in totals.values()]


def h9(rows: list[Row]) -> Cells:
    by_month: dict[int, Decimal] = defaultdict(Decimal)
    for r in rows:
        if r.category == "Dining" and in_2026(r):
            by_month[r.posted_on.month] += r.amount
    return [[min(by_month.values())]]


NOT_SPENDING = "not is_transfer and category is distinct from 'Income'"
YEAR_2026 = "posted_on between '2026-01-01' and '2026-12-31'"

HOLDOUT = [
    Question(
        101,
        "How much did I spend at Costco in 2026?",
        f"select sum(amount) from {T} where description ilike '%costco%' and {YEAR_2026}",
        lambda rows: [[total([r for r in rows if "COSTCO" in r.description and in_2026(r)])]],
    ),
    Question(
        102,
        "What was my total spending in October 2026?",
        f"select sum(amount) from {T} where {NOT_SPENDING} "
        "and posted_on between '2026-10-01' and '2026-10-31'",
        lambda rows: [
            [
                total(
                    [
                        r
                        for r in rows
                        if is_spending(r) and between(r, date(2026, 10, 1), date(2026, 10, 31))
                    ]
                )
            ]
        ],
    ),
    Question(
        103,
        "Which merchant did I spend the most at in 2026, not counting rent?",
        f"select description from {T} where {NOT_SPENDING} and category is distinct from 'Rent' "
        f"and {YEAR_2026} group by description order by sum(amount) asc limit 1",
        h3,
    ),
    Question(
        104,
        "What was my smallest grocery purchase in 2026? Refunds are not purchases.",
        f"select max(amount) from {T} where category = 'Groceries' and amount < 0 and {YEAR_2026}",
        lambda rows: [
            [
                max(
                    r.amount
                    for r in rows
                    if r.category == "Groceries" and r.amount < 0 and in_2026(r)
                )
            ]
        ],
    ),
    Question(
        105,
        "How many dining transactions did I have in March 2026?",
        f"select count(*) from {T} where category = 'Dining' "
        "and posted_on between '2026-03-01' and '2026-03-31'",
        lambda rows: [
            [
                sum(
                    r.category == "Dining" and between(r, date(2026, 3, 1), date(2026, 3, 31))
                    for r in rows
                )
            ]
        ],
    ),
    Question(
        106,
        "Show my total spending for each category in Q1 2026.",
        f"select sum(amount) from {T} where {NOT_SPENDING} "
        "and posted_on between '2026-01-01' and '2026-03-31' group by category",
        h6,
    ),
    Question(
        107,
        "How much have I paid Bell Internet in 2026?",
        f"select sum(amount) from {T} where description ilike '%bell%' and {YEAR_2026}",
        lambda rows: [[total([r for r in rows if "BELL" in r.description and in_2026(r)])]],
    ),
    Question(
        108,
        "What was my NS Power bill in July 2026?",
        f"select sum(amount) from {T} where description ilike '%ns power%' "
        "and posted_on between '2026-07-01' and '2026-07-31'",
        lambda rows: [
            [
                total(
                    [
                        r
                        for r in rows
                        if "NS POWER" in r.description
                        and between(r, date(2026, 7, 1), date(2026, 7, 31))
                    ]
                )
            ]
        ],
    ),
    Question(
        109,
        "Which month in 2026 did I spend the most on dining, and how much was it?",
        f"select sum(amount) from {T} where category = 'Dining' and {YEAR_2026} "
        "group by date_trunc('month', posted_on) order by 1 asc limit 1",
        h9,
    ),
    Question(
        110,
        "How much did I pay toward my Visa from my chequing account in 2026?",
        f"select sum(amount) from {T} where account = 'Everyday Chequing' "
        f"and description ilike '%visa payment%' and {YEAR_2026}",
        lambda rows: [
            [
                total(
                    [
                        r
                        for r in rows
                        if r.account == "Everyday Chequing"
                        and "VISA PAYMENT" in r.description
                        and in_2026(r)
                    ]
                )
            ]
        ],
    ),
]
