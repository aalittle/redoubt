# ruff: noqa: E501
"""Spike (issue #57): a fourth held-out set, written blind to the system under test.

Today is frozen at 2026-11-02. Spending means rows that are not transfers and not income.
"This year" is 2026; "last month" is October 2026; "last year" is 2025.
Each check computes its answer in plain Python from the rows, independently of the gold SQL.
"""

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from datetime import date
from decimal import Decimal

from data import Row
from questions import Cells, Question, between, total

T = "ask.transactions"
SPEND = "not is_transfer and category is distinct from 'Income'"

TODAY = date(2026, 11, 2)
YEAR_START = date(2026, 1, 1)
OCT = (date(2026, 10, 1), date(2026, 10, 31))
SEP = (date(2026, 9, 1), date(2026, 9, 30))
SUMMER = (date(2026, 6, 1), date(2026, 8, 31))
H1 = (date(2026, 1, 1), date(2026, 6, 30))


def spending(rows: Iterable[Row]) -> list[Row]:
    return [r for r in rows if not r.is_transfer and r.category != "Income"]


def spent(rows: Iterable[Row]) -> Decimal:
    """Money spent, as a positive number; refunds reduce it."""
    return -total(list(rows))


def unique_top(scores: dict[str, Decimal] | Counter[str], n: int = 1) -> list[str]:
    """Top n keys by score; fails if the cut is a tie, so the question stays unambiguous."""
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    if len(ranked) > n and ranked[n - 1][1] == ranked[n][1]:
        raise AssertionError(f"tie at rank {n}: {ranked[: n + 1]}")
    return [k for k, _ in ranked[:n]]


def where(
    category: str | None = None,
    description: str | None = None,
    start: date = date(2000, 1, 1),
    end: date = TODAY,
    posted_only: bool = False,
) -> Callable[[list[Row]], list[Row]]:
    def pick(rows: list[Row]) -> list[Row]:
        return [
            r
            for r in spending(rows)
            if (category is None or r.category == category)
            and (description is None or r.description == description)
            and between(r, start, end)
            and (not posted_only or r.status == "posted")
        ]

    return pick


def spent_check(**kwargs: object) -> Callable[[list[Row]], Cells]:
    pick = where(**kwargs)  # type: ignore[arg-type]

    def check(rows: list[Row]) -> Cells:
        return [[spent(pick(rows))]]

    return check


def count_check(**kwargs: object) -> Callable[[list[Row]], Cells]:
    pick = where(**kwargs)  # type: ignore[arg-type]

    def check(rows: list[Row]) -> Cells:
        return [[len(pick(rows))]]

    return check


def month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


# ---- hard checks -------------------------------------------------------------------------


def q408(rows: list[Row]) -> Cells:
    names = {
        r.description for r in where(category="Travel", start=YEAR_START)(rows) if r.amount < 0
    }
    return [[n] for n in names]


def q415(rows: list[Row]) -> Cells:
    groceries = where(category="Groceries", start=OCT[0], end=OCT[1])(rows)
    biggest = max(groceries, key=lambda r: -r.amount)
    if sum(1 for r in groceries if r.amount == biggest.amount) > 1:
        raise AssertionError("tie for biggest grocery purchase")
    return [[biggest.description, -biggest.amount]]


def q421(rows: list[Row]) -> Cells:
    by_month: dict[str, Decimal] = defaultdict(Decimal)
    for r in where(category="Groceries", start=YEAR_START)(rows):
        by_month[month_key(r.posted_on)] -= r.amount
    return [[m] for m in unique_top(by_month)]


def q422(rows: list[Row]) -> Cells:
    dining = where(category="Dining", start=YEAR_START, end=OCT[1], posted_only=True)(rows)
    return [[spent(dining) / 10]]


def q423(rows: list[Row]) -> Cells:
    refunds = [r for r in where(start=YEAR_START)(rows) if r.amount > 0]
    return [[total(refunds)]]


def q425(rows: list[Row]) -> Cells:
    loose = [r for r in spending(rows) if r.category is None]
    return [[spent(loose), len(loose)]]


def q426(rows: list[Row]) -> Cells:
    by_day: dict[str, Decimal] = defaultdict(Decimal)
    for r in where(category="Dining", posted_only=True)(rows):
        by_day[r.posted_on.strftime("%A")] -= r.amount
    return [[d] for d in unique_top(by_day)]


def q427(rows: list[Row]) -> Cells:
    gas = spent(where(category="Gas", start=H1[0], end=H1[1])(rows))
    dining = spent(where(category="Dining", start=H1[0], end=H1[1])(rows))
    if gas == dining:
        raise AssertionError("tie")
    return [["Gas" if gas > dining else "Dining"]]


def q428(rows: list[Row]) -> Cells:
    may = spent(where(category="Groceries", start=date(2026, 5, 1), end=date(2026, 5, 31))(rows))
    april = spent(where(category="Groceries", start=date(2026, 4, 1), end=date(2026, 4, 30))(rows))
    return [[may - april]]


def q429(rows: list[Row]) -> Cells:
    picked = where(start=OCT[0], end=OCT[1], posted_only=True)(rows)
    return [[spent(r for r in picked if r.category != "Rent")]]


def q430(rows: list[Row]) -> Cells:
    by_merchant: dict[str, Decimal] = defaultdict(Decimal)
    for r in where(start=YEAR_START)(rows):
        if r.category != "Rent":
            by_merchant[r.description] -= r.amount
    return [[m] for m in unique_top(by_merchant, 3)]


def q431(rows: list[Row]) -> Cells:
    bought = {
        r.posted_on.month
        for r in where(description="CANADIAN TIRE", start=YEAR_START)(rows)
        if r.amount < 0
    }
    return [[f"2026-{m:02d}"] for m in range(1, 11) if m not in bought]


def q432(rows: list[Row]) -> Cells:
    trips = where(description="COSTCO WHSE #1550", start=YEAR_START)(rows)
    return [[spent(trips) / len(trips)]]


def q433(rows: list[Row]) -> Cells:
    by_month: dict[str, Decimal] = defaultdict(Decimal)
    for r in where(category="Gas", start=SUMMER[0], end=SUMMER[1])(rows):
        by_month[month_key(r.posted_on)] -= r.amount
    return [[m, v] for m, v in by_month.items()]


def q434(rows: list[Row]) -> Cells:
    moved = [
        r
        for r in rows
        if r.is_transfer
        and r.account_kind == "savings"
        and r.amount > 0
        and between(r, YEAR_START, TODAY)
    ]
    return [[total(moved)]]


def q435(rows: list[Row]) -> Cells:
    return [[spent(r for r in spending(rows) if r.status == "pending")]]


def q436(rows: list[Row]) -> Cells:
    by_month: dict[str, Decimal] = defaultdict(Decimal)
    for r in where(category="Groceries", start=YEAR_START)(rows):
        by_month[month_key(r.posted_on)] -= r.amount
    return [[sum(1 for v in by_month.values() if v > 1000)]]


def q437(rows: list[Row]) -> Cells:
    return [[spent(r for r in spending(rows) if r.description.startswith("HILTON HALIFAX"))]]


def q438(rows: list[Row]) -> Cells:
    return [[spent(where(category="Utilities", start=YEAR_START, end=OCT[1])(rows)) / 10]]


def q439(rows: list[Row]) -> Cells:
    visits = Counter(r.description for r in where(start=OCT[0], end=OCT[1], posted_only=True)(rows))
    return [[m] for m in unique_top(visits)]


def q440(rows: list[Row]) -> Cells:
    weekend = [r for r in where(start=SEP[0], end=SEP[1])(rows) if r.posted_on.weekday() >= 5]
    return [[spent(weekend)]]


HOLDOUT4: list[Question] = [
    Question(
        401,
        "How much did we spend on groceries last month? Count the pending ones too.",
        f"select sum(spend) from {T} where category = 'Groceries' and posted_on between '2026-10-01' and '2026-10-31'",
        spent_check(category="Groceries", start=OCT[0], end=OCT[1]),
    ),
    Question(
        402,
        "What did we drop at Timmies last month?",
        f"select sum(spend) from {T} where description = 'TIM HORTONS #3301' and posted_on between '2026-10-01' and '2026-10-31'",
        spent_check(description="TIM HORTONS #3301", start=OCT[0], end=OCT[1]),
    ),
    Question(
        403,
        "how many times did we hit Starbucks in september",
        f"select count(*) from {T} where description = 'STARBUCKS #7781' and posted_on between '2026-09-01' and '2026-09-30'",
        count_check(description="STARBUCKS #7781", start=SEP[0], end=SEP[1]),
    ),
    Question(
        404,
        "What has Netflix cost us so far this year?",
        f"select sum(spend) from {T} where description = 'NETFLIX.COM' and posted_on between '2026-01-01' and '2026-11-02'",
        spent_check(description="NETFLIX.COM", start=YEAR_START),
    ),
    Question(
        405,
        "How much rent have we paid in total, across everything on record?",
        f"select sum(spend) from {T} where category = 'Rent'",
        spent_check(category="Rent"),
    ),
    Question(
        406,
        "What did gas cost us over the summer, June through August?",
        f"select sum(spend) from {T} where category = 'Gas' and posted_on between '2026-06-01' and '2026-08-31'",
        spent_check(category="Gas", start=SUMMER[0], end=SUMMER[1]),
    ),
    Question(
        407,
        "How much went to Costco in the first half of this year?",
        f"select sum(spend) from {T} where description = 'COSTCO WHSE #1550' and posted_on between '2026-01-01' and '2026-06-30'",
        spent_check(description="COSTCO WHSE #1550", start=H1[0], end=H1[1]),
    ),
    Question(
        408,
        "Which travel places did we actually buy from this year? Just the names, leave out refunds.",
        f"select distinct description from {T} where category = 'Travel' and amount < 0 and posted_on between '2026-01-01' and '2026-11-02'",
        q408,
    ),
    Question(
        409,
        "How much did we spend on health stuff in the third quarter of this year?",
        f"select sum(spend) from {T} where category = 'Health' and posted_on between '2026-07-01' and '2026-09-30'",
        spent_check(category="Health", start=date(2026, 7, 1), end=date(2026, 9, 30)),
    ),
    Question(
        410,
        "What were our utilities this March?",
        f"select sum(spend) from {T} where category = 'Utilities' and posted_on between '2026-03-01' and '2026-03-31'",
        spent_check(category="Utilities", start=date(2026, 3, 1), end=date(2026, 3, 31)),
    ),
    Question(
        411,
        "How many grocery runs did we do in May?",
        f"select count(*) from {T} where category = 'Groceries' and posted_on between '2026-05-01' and '2026-05-31'",
        count_check(category="Groceries", start=date(2026, 5, 1), end=date(2026, 5, 31)),
    ),
    Question(
        412,
        "What did Spotify cost us last year?",
        f"select sum(spend) from {T} where description = 'SPOTIFY P0A1B2' and posted_on between '2025-01-01' and '2025-12-31'",
        spent_check(description="SPOTIFY P0A1B2", start=date(2025, 1, 1), end=date(2025, 12, 31)),
    ),
    Question(
        413,
        "How much did we spend on Amazon in July?",
        f"select sum(spend) from {T} where description = 'AMAZON.CA' and posted_on between '2026-07-01' and '2026-07-31'",
        spent_check(description="AMAZON.CA", start=date(2026, 7, 1), end=date(2026, 7, 31)),
    ),
    Question(
        414,
        "How much did we spend eating out across August and September?",
        f"select sum(spend) from {T} where category = 'Dining' and posted_on between '2026-08-01' and '2026-09-30'",
        spent_check(category="Dining", start=date(2026, 8, 1), end=SEP[1]),
    ),
    Question(
        415,
        "What was our single biggest grocery purchase last month, where and how much?",
        f"select description, spend from {T} where category = 'Groceries' and posted_on between '2026-10-01' and '2026-10-31' order by spend desc limit 1",
        q415,
    ),
    Question(
        416,
        "All in, how much did we spend in September?",
        f"select sum(spend) from {T} where {SPEND} and posted_on between '2026-09-01' and '2026-09-30'",
        spent_check(start=SEP[0], end=SEP[1]),
    ),
    Question(
        417,
        "What have we spent at Shoppers this year?",
        f"select sum(spend) from {T} where description = 'SHOPPERS DRUG MART' and posted_on between '2026-01-01' and '2026-11-02'",
        spent_check(description="SHOPPERS DRUG MART", start=YEAR_START),
    ),
    Question(
        418,
        "How many times did we fill up the car last month, counting the one that's still pending?",
        f"select count(*) from {T} where category = 'Gas' and posted_on between '2026-10-01' and '2026-10-31'",
        count_check(category="Gas", start=OCT[0], end=OCT[1]),
    ),
    Question(
        419,
        "What did we spend at Esso over the summer (June, July and August)?",
        f"select sum(spend) from {T} where description = 'ESSO 2231' and posted_on between '2026-06-01' and '2026-08-31'",
        spent_check(description="ESSO 2231", start=SUMMER[0], end=SUMMER[1]),
    ),
    Question(
        420,
        "Total we've paid Bell for internet so far this year?",
        f"select sum(spend) from {T} where description = 'BELL INTERNET' and posted_on between '2026-01-01' and '2026-11-02'",
        spent_check(description="BELL INTERNET", start=YEAR_START),
    ),
    Question(
        421,
        "Which month this year was our biggest for groceries?",
        f"select month from {T} where category = 'Groceries' and year = 2026 group by month order by sum(spend) desc limit 1",
        q421,
    ),
    Question(
        422,
        "On average, what do we spend on dining out per month this year, January to October, posted charges only?",
        f"select sum(spend) / 10 from {T} where category = 'Dining' and status = 'posted' and posted_on between '2026-01-01' and '2026-10-31'",
        q422,
    ),
    Question(
        423,
        "How much have we gotten back in refunds this year, all together?",
        f"select sum(amount) from {T} where {SPEND} and amount > 0 and posted_on between '2026-01-01' and '2026-11-02'",
        q423,
    ),
    Question(
        424,
        "What's our shopping spend this year once you net out the refunds?",
        f"select sum(spend) from {T} where category = 'Shopping' and posted_on between '2026-01-01' and '2026-11-02'",
        spent_check(category="Shopping", start=YEAR_START),
    ),
    Question(
        425,
        "How many charges have no category at all, and how much do they add up to?",
        f"select sum(spend), count(*) from {T} where {SPEND} and category is null",
        q425,
    ),
    Question(
        426,
        "Across everything on record, which day of the week do we spend the most eating out? Posted charges only.",
        f"select trim(to_char(posted_on, 'FMDay')) from {T} where category = 'Dining' and status = 'posted' group by 1 order by sum(spend) desc limit 1",
        q426,
    ),
    Question(
        427,
        "In the first half of this year, did gas or eating out cost us more?",
        f"select category from {T} where category in ('Gas', 'Dining') and posted_on between '2026-01-01' and '2026-06-30' group by category order by sum(spend) desc limit 1",
        q427,
    ),
    Question(
        428,
        "How much more did groceries run us in May compared to April?",
        f"select sum(spend) filter (where month = '2026-05') - sum(spend) filter (where month = '2026-04') from {T} where category = 'Groceries'",
        q428,
    ),
    Question(
        429,
        "Leaving rent out, what did we spend last month? Only stuff that's posted.",
        f"select sum(spend) from {T} where {SPEND} and category is distinct from 'Rent' and status = 'posted' and posted_on between '2026-10-01' and '2026-10-31'",
        q429,
    ),
    Question(
        430,
        "Not counting rent, which three places have we spent the most at this year?",
        f"select description from {T} where {SPEND} and category is distinct from 'Rent' and posted_on between '2026-01-01' and '2026-11-02' group by description order by sum(spend) desc limit 3",
        q430,
    ),
    Question(
        431,
        "Which months this year (January to October) did we not buy anything at Canadian Tire?",
        f"select to_char(m, 'YYYY-MM') from generate_series('2026-01-01'::date, '2026-10-01'::date, interval '1 month') m where not exists (select 1 from {T} t where t.description = 'CANADIAN TIRE' and t.amount < 0 and date_trunc('month', t.posted_on) = m)",
        q431,
    ),
    Question(
        432,
        "What's our average Costco trip this year?",
        f"select avg(spend) from {T} where description = 'COSTCO WHSE #1550' and posted_on between '2026-01-01' and '2026-11-02'",
        q432,
    ),
    Question(
        433,
        "Break down our gas spending month by month for the summer, June to August.",
        f"select month, sum(spend) from {T} where category = 'Gas' and posted_on between '2026-06-01' and '2026-08-31' group by month",
        q433,
    ),
    Question(
        434,
        "How much have we moved into savings so far this year?",
        f"select sum(amount) from {T} where is_transfer and account_kind = 'savings' and amount > 0 and posted_on between '2026-01-01' and '2026-11-02'",
        q434,
    ),
    Question(
        435,
        "What's the total of everything still pending?",
        f"select sum(spend) from {T} where {SPEND} and status = 'pending'",
        q435,
    ),
    Question(
        436,
        "How many months this year did groceries top $1,000? Include pending charges.",
        f"select count(*) from (select month from {T} where category = 'Groceries' and year = 2026 group by month having sum(spend) > 1000) m",
        q436,
    ),
    Question(
        437,
        "After the refund came through, what did the Hilton Halifax stay end up costing us?",
        f"select sum(spend) from {T} where description like 'HILTON HALIFAX%'",
        q437,
    ),
    Question(
        438,
        "What's our average monthly utilities bill this year, January through October?",
        f"select sum(spend) / 10 from {T} where category = 'Utilities' and posted_on between '2026-01-01' and '2026-10-31'",
        q438,
    ),
    Question(
        439,
        "Where did we go most often last month? Posted charges only.",
        f"select description from {T} where {SPEND} and status = 'posted' and posted_on between '2026-10-01' and '2026-10-31' group by description order by count(*) desc limit 1",
        q439,
    ),
    Question(
        440,
        "How much did we spend on weekends in September?",
        f"select sum(spend) from {T} where {SPEND} and posted_on between '2026-09-01' and '2026-09-30' and extract(isodow from posted_on) in (6, 7)",
        q440,
    ),
]

HARD = {416, 418, *range(421, 435), *range(436, 441)}
TAGS: dict[int, str] = {q.id: "hard" if q.id in HARD else "everyday" for q in HOLDOUT4}
