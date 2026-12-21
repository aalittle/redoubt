# ruff: noqa: E501  (gold SQL reads better unwrapped)
"""Spike (issue #26): a third held-out set, written blind to the system under test.

Today is frozen at 2026-11-02. Spending means rows that are not transfers and not income.
Each `check` computes the answer from the rows in plain Python, without the gold SQL.
"""

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal

from data import Row
from questions import Cells, Question

T = "ask.transactions"
ZERO = Decimal(0)


def is_spend(r: Row) -> bool:
    return not r.is_transfer and r.category != "Income"


def spend(r: Row) -> Decimal:
    return -r.amount if is_spend(r) else ZERO


def in_month(r: Row, year: int, month: int) -> bool:
    return r.posted_on.year == year and r.posted_on.month == month


def in_range(r: Row, start: date, end: date) -> bool:
    return start <= r.posted_on <= end


def sum_spend(rows: list[Row]) -> Decimal:
    return sum((spend(r) for r in rows), ZERO)


# ---- everyday ----


def c301(rows: list[Row]) -> Cells:
    return [[sum_spend([r for r in rows if r.category == "Gas" and in_month(r, 2026, 9)])]]


def c302(rows: list[Row]) -> Cells:
    n = sum(1 for r in rows if "STARBUCKS" in r.description and in_month(r, 2026, 8))
    return [[n]]


def c303(rows: list[Row]) -> Cells:
    hits = [r for r in rows if "NETFLIX" in r.description and r.posted_on.year == 2026]
    return [[sum_spend(hits)]]


def c304(rows: list[Row]) -> Cells:
    q3 = [
        r for r in rows if r.category == "Rent" and in_range(r, date(2026, 7, 1), date(2026, 9, 30))
    ]
    return [[sum_spend(q3)]]


def c305(rows: list[Row]) -> Cells:
    return [[sum_spend([r for r in rows if "COSTCO" in r.description and in_month(r, 2026, 3)])]]


def c306(rows: list[Row]) -> Cells:
    hits = [r for r in rows if r.category == "Dining" and in_month(r, 2026, 10)]
    return [[sum_spend([r for r in hits if r.status == "posted"])]]


def c307(rows: list[Row]) -> Cells:
    return [[len([r for r in rows if r.status == "pending"])]]


def c308(rows: list[Row]) -> Cells:
    return [[sum_spend([r for r in rows if r.status == "pending"])]]


def c309(rows: list[Row]) -> Cells:
    hits = [r for r in rows if r.category == "Utilities" and in_month(r, 2025, 12)]
    return [[sum_spend(hits)]]


def c310(rows: list[Row]) -> Cells:
    hits = [spend(r) for r in rows if r.category == "Groceries" and r.posted_on.year == 2026]
    return [[max(hits)]]


def c311(rows: list[Row]) -> Cells:
    q2 = [
        r
        for r in rows
        if "AMAZON" in r.description and in_range(r, date(2026, 4, 1), date(2026, 6, 30))
    ]
    return [[sum_spend(q2)]]


def c312(rows: list[Row]) -> Cells:
    return [[sum_spend([r for r in rows if "SPOTIFY" in r.description])]]


def c313(rows: list[Row]) -> Cells:
    h1 = [
        r
        for r in rows
        if r.category == "Health" and in_range(r, date(2026, 1, 1), date(2026, 6, 30))
    ]
    return [[sum_spend(h1)]]


def c314(rows: list[Row]) -> Cells:
    return [[len([r for r in rows if r.category == "Gas" and in_month(r, 2026, 7)])]]


def c315(rows: list[Row]) -> Cells:
    hits = [r for r in rows if "TIM HORTONS" in r.description and r.posted_on.year == 2026]
    return [[sum_spend(hits)]]


def c316(rows: list[Row]) -> Cells:
    return [[sum_spend([r for r in rows if in_month(r, 2026, 10)])]]


def c317(rows: list[Row]) -> Cells:
    return [[sum_spend([r for r in rows if "BELL" in r.description and r.posted_on.year == 2026])]]


# ---- hard ----


def c318(rows: list[Row]) -> Cells:
    return [[sum_spend([r for r in rows if r.category == "Travel" and in_month(r, 2026, 8)])]]


def c319(rows: list[Row]) -> Cells:
    return [[sum_spend([r for r in rows if r.category is None])]]


def c320(rows: list[Row]) -> Cells:
    return [[r.posted_on, spend(r)] for r in rows if r.category is None]


def c321(rows: list[Row]) -> Cells:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for r in rows:
        if in_range(r, date(2026, 1, 1), date(2026, 3, 31)) and r.category not in (None, "Rent"):
            totals[r.category] += spend(r)
    return [[max(totals, key=lambda k: totals[k])]]


def c322(rows: list[Row]) -> Cells:
    posted = [r for r in rows if r.category == "Groceries" and r.status == "posted"]
    return [[sum_spend(posted) / 12]]


def c323(rows: list[Row]) -> Cells:
    totals: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
    for r in rows:
        if r.category == "Dining" and r.status == "posted":
            totals[(r.posted_on.year, r.posted_on.month)] += spend(r)
    year, month = max(totals, key=lambda k: totals[k])
    return [[f"{year}-{month:02d}"]]


def c324(rows: list[Row]) -> Cells:
    def month_total(m: int) -> Decimal:
        hits = [
            r
            for r in rows
            if r.category == "Groceries" and r.status == "posted" and in_month(r, 2026, m)
        ]
        return sum_spend(hits)

    return [[month_total(10) - month_total(9)]]


def c325(rows: list[Row]) -> Cells:
    weekend = [r for r in rows if in_month(r, 2026, 9) and r.posted_on.weekday() >= 5]
    return [[sum_spend(weekend)]]


def c326(rows: list[Row]) -> Cells:
    names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    counts = Counter(
        names[r.posted_on.weekday()]
        for r in rows
        if r.category == "Dining" and r.posted_on.year == 2026
    )
    (day, n), (_, runner_up) = counts.most_common(2)
    assert n > runner_up, "tie: question would be ambiguous"
    return [[day]]


def c327(rows: list[Row]) -> Cells:
    return [[sum_spend([r for r in rows if r.category == "Shopping" and in_month(r, 2026, 6)])]]


def c328(rows: list[Row]) -> Cells:
    refunds = [r.amount for r in rows if is_spend(r) and r.amount > 0 and r.posted_on.year == 2026]
    return [[sum(refunds, ZERO)]]


def c329(rows: list[Row]) -> Cells:
    moved = [
        r.amount
        for r in rows
        if r.account_kind == "savings" and r.is_transfer and r.posted_on.year == 2026
    ]
    return [[sum(moved, ZERO)]]


def c330(rows: list[Row]) -> Cells:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for r in rows:
        if r.category == "Groceries" and in_range(r, date(2026, 7, 1), date(2026, 9, 30)):
            totals[r.description] += spend(r)
    return [[k, v] for k, v in totals.items()]


def c331(rows: list[Row]) -> Cells:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for r in rows:
        if r.posted_on.year == 2026 and is_spend(r) and r.category != "Rent":
            totals[r.description] += spend(r)
    ranked = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    assert ranked[2][1] > ranked[3][1], "tie at third place"
    return [[name] for name, _ in ranked[:3]]


def c332(rows: list[Row]) -> Cells:
    months = [(2025, 11), (2025, 12)] + [(2026, m) for m in range(1, 11)]
    travelled = {(r.posted_on.year, r.posted_on.month) for r in rows if r.category == "Travel"}
    return [[sum(1 for m in months if m not in travelled)]]


def c333(rows: list[Row]) -> Cells:
    hits = [spend(r) for r in rows if r.category == "Dining" and in_month(r, 2026, 8)]
    return [[sum(hits, ZERO) / len(hits)]]


def c334(rows: list[Row]) -> Cells:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for r in rows:
        if r.category == "Groceries" and in_range(r, date(2026, 1, 1), date(2026, 9, 30)):
            totals[f"2026-Q{(r.posted_on.month - 1) // 3 + 1}"] += spend(r)
    return [[k, v] for k, v in totals.items()]


def c335(rows: list[Row]) -> Cells:
    hits = [
        r
        for r in rows
        if "SOBEYS" in r.description and r.posted_on.year == 2026 and r.status == "posted"
    ]
    return [[sum_spend(hits)]]


def c336(rows: list[Row]) -> Cells:
    bills = [r for r in rows if "NS POWER" in r.description and r.posted_on.year == 2026]
    top = max(bills, key=spend)
    assert sum(1 for b in bills if spend(b) == spend(top)) == 1, "tie"
    return [[f"{top.posted_on:%Y-%m}", spend(top)]]


HOLDOUT3: list[Question] = [
    Question(
        301,
        "How much did I spend on gas in September 2026?",
        f"select sum(spend) from {T} where category = 'Gas' and month = '2026-09'",
        c301,
    ),
    Question(
        302,
        "How many times did I go to Starbucks in August 2026?",
        f"select count(*) from {T} where description ilike '%starbucks%' and month = '2026-08'",
        c302,
    ),
    Question(
        303,
        "How much have I paid for Netflix so far this year?",
        f"select sum(spend) from {T} where description ilike '%netflix%' and year = 2026",
        c303,
    ),
    Question(
        304,
        "What did rent cost me in total in the third quarter of 2026?",
        f"select sum(spend) from {T} where category = 'Rent' and quarter = '2026-Q3'",
        c304,
    ),
    Question(
        305,
        "How much did I spend at Costco in March 2026?",
        f"select sum(spend) from {T} where description ilike '%costco%' and month = '2026-03'",
        c305,
    ),
    Question(
        306,
        "How much did I spend eating out last month? Only count posted transactions.",
        f"select sum(spend) from {T} where category = 'Dining' and month = '2026-10' and status = 'posted'",
        c306,
    ),
    Question(
        307,
        "How many transactions are still pending?",
        f"select count(*) from {T} where status = 'pending'",
        c307,
    ),
    Question(
        308,
        "What's the total of my pending charges?",
        f"select sum(spend) from {T} where status = 'pending'",
        c308,
    ),
    Question(
        309,
        "How much were my utility bills in December 2025?",
        f"select sum(spend) from {T} where category = 'Utilities' and month = '2025-12'",
        c309,
    ),
    Question(
        310,
        "What was my single biggest grocery purchase this year? Just the amount.",
        f"select max(spend) from {T} where category = 'Groceries' and year = 2026",
        c310,
    ),
    Question(
        311,
        "How much did I spend on Amazon between April and June 2026?",
        f"select sum(spend) from {T} where description ilike '%amazon%' and quarter = '2026-Q2'",
        c311,
    ),
    Question(
        312,
        "How much have I paid Spotify in total, across all my history?",
        f"select sum(spend) from {T} where description ilike '%spotify%'",
        c312,
    ),
    Question(
        313,
        "How much did I spend on health stuff in the first half of 2026?",
        f"select sum(spend) from {T} where category = 'Health' and posted_on between '2026-01-01' and '2026-06-30'",
        c313,
    ),
    Question(
        314,
        "How many times did I buy gas in July 2026?",
        f"select count(*) from {T} where category = 'Gas' and month = '2026-07'",
        c314,
    ),
    Question(
        315,
        "How much have I spent at Tim Hortons this year?",
        f"select sum(spend) from {T} where description ilike '%tim hortons%' and year = 2026",
        c315,
    ),
    Question(
        316,
        "What was my total spending last month, pending charges included?",
        f"select sum(spend) from {T} where month = '2026-10'",
        c316,
    ),
    Question(
        317,
        "How much have I paid Bell for internet in 2026?",
        f"select sum(spend) from {T} where description ilike '%bell%' and year = 2026",
        c317,
    ),
    Question(
        318,
        "What did travel actually cost me in August 2026 once the refund came back?",
        f"select sum(spend) from {T} where category = 'Travel' and month = '2026-08'",
        c318,
    ),
    Question(
        319,
        "How much have I spent on things that don't have a category?",
        f"select sum(spend) from {T} where category is null",
        c319,
    ),
    Question(
        320,
        "List my uncategorized transactions with the date and amount.",
        f"select posted_on, spend from {T} where category is null",
        c320,
    ),
    Question(
        321,
        "Apart from rent, which category did I spend the most on in Q1 2026?",
        f"select category from {T} where quarter = '2026-Q1' and category <> 'Rent' "
        "group by category order by sum(spend) desc limit 1",
        c321,
    ),
    Question(
        322,
        "What's my average monthly grocery spend over the last 12 months (November 2025 "
        "through October 2026)? Posted transactions only.",
        f"select sum(spend) / 12 from {T} where category = 'Groceries' and status = 'posted' "
        "and posted_on between '2025-11-01' and '2026-10-31'",
        c322,
    ),
    Question(
        323,
        "Which month did I spend the most on dining out? Posted transactions only.",
        f"select month from {T} where category = 'Dining' and status = 'posted' "
        "group by month order by sum(spend) desc limit 1",
        c323,
    ),
    Question(
        324,
        "How much more did I spend on groceries in October 2026 than in September 2026? "
        "Posted only; negative if October was lower.",
        f"select sum(spend) filter (where month = '2026-10') - sum(spend) filter (where month = '2026-09') "
        f"from {T} where category = 'Groceries' and status = 'posted'",
        c324,
    ),
    Question(
        325,
        "How much did I spend on weekends in September 2026?",
        f"select sum(spend) from {T} where month = '2026-09' and extract(isodow from posted_on) in (6, 7)",
        c325,
    ),
    Question(
        326,
        "Which day of the week do I eat out most often this year?",
        f"select trim(to_char(posted_on, 'Day')) from {T} where category = 'Dining' and year = 2026 "
        "group by 1 order by count(*) desc limit 1",
        c326,
    ),
    Question(
        327,
        "What was my net shopping spend in June 2026 after the Canadian Tire refund?",
        f"select sum(spend) from {T} where category = 'Shopping' and month = '2026-06'",
        c327,
    ),
    Question(
        328,
        "How much money did I get back in refunds this year?",
        f"select sum(amount) from {T} where year = 2026 and amount > 0 and not is_transfer "
        "and category is distinct from 'Income'",
        c328,
    ),
    Question(
        329,
        "How much did I move into savings in 2026?",
        f"select sum(amount) from {T} where year = 2026 and account_kind = 'savings' and is_transfer",
        c329,
    ),
    Question(
        330,
        "Break down my grocery spending in Q3 2026 by store.",
        f"select description, sum(spend) from {T} where category = 'Groceries' and quarter = '2026-Q3' "
        "group by description",
        c330,
    ),
    Question(
        331,
        "Not counting rent, which three merchants did I spend the most at this year? Just the names.",
        f"select description from {T} where year = 2026 and spend <> 0 and category is distinct from 'Rent' "
        "group by description order by sum(spend) desc limit 3",
        c331,
    ),
    Question(
        332,
        "In the 12 months from November 2025 to October 2026, how many months had no travel "
        "spending at all?",
        "select count(*) from generate_series(date '2025-11-01', date '2026-10-01', interval '1 month') m "
        f"where not exists (select 1 from {T} t where t.category = 'Travel' "
        "and t.month = to_char(m, 'YYYY-MM'))",
        c332,
    ),
    Question(
        333,
        "What was my average dining bill in August 2026?",
        f"select avg(spend) from {T} where category = 'Dining' and month = '2026-08'",
        c333,
    ),
    Question(
        334,
        "Show my grocery spending for each quarter of 2026 so far, up to the end of September.",
        f"select quarter, sum(spend) from {T} where category = 'Groceries' "
        "and quarter in ('2026-Q1', '2026-Q2', '2026-Q3') group by quarter",
        c334,
    ),
    Question(
        335,
        "How much have I spent at Sobeys this year, net of refunds? Posted only.",
        f"select sum(spend) from {T} where description ilike '%sobeys%' and year = 2026 and status = 'posted'",
        c335,
    ),
    Question(
        336,
        "Which month this year had my highest NS Power bill, and how much was it?",
        f"select month, spend from {T} where description ilike '%ns power%' and year = 2026 "
        "order by spend desc limit 1",
        c336,
    ),
]

TAGS: dict[int, str] = {i: "everyday" for i in range(301, 318)} | {
    i: "hard" for i in range(318, 337)
}
