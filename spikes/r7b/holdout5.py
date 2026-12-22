# ruff: noqa: E501
"""A fifth held-out set, written blind to the system under test.

Today is frozen at 2026-11-02. Spending means rows that are not transfers and not income;
refunds reduce it. "This year" is 2026-01..2026-10; "last month" is 2026-10; "last year" is 2025.
Each check computes its answer in plain Python from the rows, independently of the gold SQL.
"""

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from decimal import Decimal

from data import Row
from questions import Cells, Question

T = "ask.transactions"


def spend(r: Row) -> Decimal:
    if r.is_transfer or r.category == "Income":
        return Decimal(0)
    return -r.amount


def month_of(r: Row) -> str:
    return f"{r.posted_on.year:04d}-{r.posted_on.month:02d}"


def quarter_of(r: Row) -> str:
    return f"{r.posted_on.year:04d}-Q{(r.posted_on.month - 1) // 3 + 1}"


def merchant_of(r: Row) -> str:
    """Description lowercased, with ' refund' and a trailing store-number token removed."""
    words = r.description.lower().split()
    if words and words[-1] == "refund":
        words = words[:-1]
    if len(words) > 1 and any(ch.isdigit() for ch in words[-1]):
        words = words[:-1]
    return " ".join(words)


def months(first: str, last: str) -> Callable[[Row], bool]:
    return lambda r: first <= month_of(r) <= last


THIS_YEAR = months("2026-01", "2026-10")
LAST_MONTH = months("2026-10", "2026-10")


def pick(
    rows: Iterable[Row],
    *,
    when: Callable[[Row], bool] = lambda r: True,
    category: str | None = None,
    merchants: tuple[str, ...] = (),
    account: str | None = None,
    posted_only: bool = False,
    exclude: tuple[str, ...] = (),
) -> list[Row]:
    out: list[Row] = []
    for r in rows:
        if r.is_transfer or r.category == "Income":
            continue
        if not when(r):
            continue
        if category is not None and r.category != category:
            continue
        if merchants and merchant_of(r) not in merchants:
            continue
        if account is not None and r.account != account:
            continue
        if posted_only and r.status != "posted":
            continue
        if r.category is not None and r.category in exclude:
            continue
        out.append(r)
    return out


def total_spend(rows: Iterable[Row]) -> Decimal:
    return sum((spend(r) for r in rows), Decimal(0))


def purchases(rows: Iterable[Row]) -> list[Row]:
    return [r for r in rows if spend(r) > 0]


def unique_top(
    scores: dict[str, Decimal] | Counter[str], n: int = 1, lowest: bool = False
) -> list[str]:
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=not lowest)
    if len(ranked) > n and ranked[n - 1][1] == ranked[n][1]:
        raise AssertionError(f"tie at rank {n}: {ranked[: n + 1]}")
    return [k for k, _ in ranked[:n]]


def total_check(**kw: object) -> Callable[[list[Row]], Cells]:
    def check(rows: list[Row]) -> Cells:
        return [[total_spend(pick(rows, **kw))]]  # type: ignore[arg-type]

    return check


def count_check(**kw: object) -> Callable[[list[Row]], Cells]:
    def check(rows: list[Row]) -> Cells:
        return [[len(purchases(pick(rows, **kw)))]]  # type: ignore[arg-type]

    return check


# ---- individual checks ------------------------------------------------------------------


def c507(rows: list[Row]) -> Cells:
    amounts = sorted(
        (
            spend(r)
            for r in purchases(pick(rows, when=months("2026-07", "2026-07"), category="Groceries"))
        ),
        reverse=True,
    )
    assert amounts[0] != amounts[1], "tie"
    return [[amounts[0]]]


def c508(rows: list[Row]) -> Cells:
    bought = purchases(pick(rows, when=THIS_YEAR, category="Groceries"))
    return [[total_spend(bought) / len(bought)]]


def c518(rows: list[Row]) -> Cells:
    refunds = [r for r in pick(rows, when=THIS_YEAR) if spend(r) < 0]
    return [[-total_spend(refunds)]]


def c519(rows: list[Row]) -> Cells:
    got = [r.amount for r in rows if r.category == "Income" and months("2026-09", "2026-09")(r)]
    return [[sum(got, Decimal(0))]]


def c521(rows: list[Row]) -> Cells:
    by_cat: dict[str, Decimal] = defaultdict(Decimal)
    for r in pick(rows, when=months("2026-07", "2026-09"), exclude=("Rent",)):
        by_cat[str(r.category)] += spend(r)
    return [[c] for c in unique_top(by_cat)]


def c522(rows: list[Row]) -> Cells:
    by_month: dict[str, Decimal] = defaultdict(Decimal)
    for r in pick(rows, when=THIS_YEAR, category="Groceries"):
        by_month[month_of(r)] += spend(r)
    return [[m, v] for m, v in by_month.items()]


def c523(rows: list[Row]) -> Cells:
    by_m: dict[str, Decimal] = defaultdict(Decimal)
    for r in pick(rows, when=THIS_YEAR):
        by_m[merchant_of(r)] += spend(r)
    return [[m] for m in unique_top(by_m, 3)]


def c524(rows: list[Row]) -> Cells:
    return [[total_spend(pick(rows, when=THIS_YEAR, category="Dining")) / 10]]


def c525(rows: list[Row]) -> Cells:
    by_month: dict[str, Decimal] = defaultdict(Decimal)
    for r in pick(rows, category="Gas"):
        by_month[month_of(r)] += spend(r)
    return [[m] for m in unique_top(by_month)]


def c527(rows: list[Row]) -> Cells:
    amounts = sorted(
        spend(r) for r in purchases(pick(rows, when=THIS_YEAR, merchants=("pizza delight",)))
    )
    assert amounts[0] != amounts[1], "tie"
    return [[amounts[0]]]


def c529(rows: list[Row]) -> Cells:
    sep = months("2026-09", "2026-09")
    dining = total_spend(pick(rows, when=sep, category="Dining"))
    groceries = total_spend(pick(rows, when=sep, category="Groceries"))
    assert dining != groceries
    return [["Dining" if dining > groceries else "Groceries"]]


def c530(rows: list[Row]) -> Cells:
    aug = total_spend(pick(rows, when=months("2026-08", "2026-08"), category="Groceries"))
    jul = total_spend(pick(rows, when=months("2026-07", "2026-07"), category="Groceries"))
    return [[jul - aug]]


def c531(rows: list[Row]) -> Cells:
    return [[sum(1 for r in pick(rows, when=LAST_MONTH) if spend(r) > 100)]]


def c532(rows: list[Row]) -> Cells:
    big = [r for r in pick(rows, when=THIS_YEAR, account="Travel Visa") if spend(r) > 150]
    return [[total_spend(big)]]


def c533(rows: list[Row]) -> Cells:
    by_cat: dict[str | None, Decimal] = defaultdict(Decimal)
    for r in pick(rows, when=months("2026-04", "2026-06")):
        by_cat[r.category] += spend(r)
    return [[c, v] for c, v in by_cat.items()]


def c534(rows: list[Row]) -> Cells:
    by_cat: dict[str, Decimal] = defaultdict(Decimal)
    for r in pick(rows, when=months("2025-01", "2025-12")):
        by_cat[str(r.category)] += spend(r)
    return [[c] for c in unique_top(by_cat, 2)]


def c535(rows: list[Row]) -> Cells:
    year = pick(rows, when=THIS_YEAR)
    rent = total_spend(r for r in year if r.category == "Rent")
    return [[rent * 100 / total_spend(year)]]


def c536(rows: list[Row]) -> Cells:
    window = months("2025-11", "2026-10")
    got = sum((r.amount for r in rows if r.category == "Income" and window(r)), Decimal(0))
    return [[got / 12]]


def c537(rows: list[Row]) -> Cells:
    by_q: dict[str, Decimal] = defaultdict(Decimal)
    for r in pick(rows, when=THIS_YEAR):
        by_q[quarter_of(r)] += spend(r)
    return [[q, v] for q, v in by_q.items()]


def c538(rows: list[Row]) -> Cells:
    visits = Counter(
        merchant_of(r) for r in purchases(pick(rows, when=THIS_YEAR, category="Groceries"))
    )
    return [[m] for m in unique_top(visits)]


def c539(rows: list[Row]) -> Cells:
    refunds = sorted((-spend(r) for r in pick(rows) if spend(r) < 0), reverse=True)
    assert refunds[0] != refunds[1]
    return [[refunds[0]]]


HOLDOUT5: list[Question] = [
    Question(
        501,
        "how much did we spend eating out in august?",
        f"select sum(spend) from {T} where category = 'Dining' and month = '2026-08'",
        total_check(when=months("2026-08", "2026-08"), category="Dining"),
    ),
    Question(
        502,
        "What's the running total at Sobeys so far this year?",
        f"select sum(spend) from {T} where description like 'SOBEYS%' and year = 2026",
        total_check(when=THIS_YEAR, merchants=("sobeys",)),
    ),
    Question(
        503,
        "How many times did we fill up the car in Q3?",
        f"select count(*) from {T} where category = 'Gas' and quarter = '2026-Q3' and spend > 0",
        count_check(when=months("2026-07", "2026-09"), category="Gas"),
    ),
    Question(
        504,
        "amazon total, all time",
        f"select sum(spend) from {T} where description like 'AMAZON.CA%'",
        total_check(merchants=("amazon.ca",)),
    ),
    Question(
        505,
        "What did we spend in March, not counting rent?",
        f"select sum(spend) from {T} where month = '2026-03' and category is distinct from 'Rent'",
        total_check(when=months("2026-03", "2026-03"), exclude=("Rent",)),
    ),
    Question(
        506,
        "How much has the power bill come to in 2026?",
        f"select sum(spend) from {T} where description = 'NS POWER' and year = 2026",
        total_check(when=THIS_YEAR, merchants=("ns power",)),
    ),
    Question(
        507,
        "What was the biggest grocery bill in July?",
        f"select max(spend) from {T} where category = 'Groceries' and month = '2026-07'",
        c507,
    ),
    Question(
        508,
        "On average, what does a grocery run cost us this year?",
        f"select avg(spend) from {T} where category = 'Groceries' and year = 2026 and spend > 0",
        c508,
    ),
    Question(
        509,
        "how much at tims in the second quarter",
        f"select sum(spend) from {T} where description = 'TIM HORTONS #3301' and quarter = '2026-Q2'",
        total_check(when=months("2026-04", "2026-06"), merchants=("tim hortons",)),
    ),
    Question(
        510,
        "What did subscriptions cost us last year?",
        f"select sum(spend) from {T} where category = 'Subscriptions' and year = 2025",
        total_check(when=months("2025-01", "2025-12"), category="Subscriptions"),
    ),
    Question(
        511,
        "How much went on the Visa in September?",
        f"select sum(spend) from {T} where account = 'Travel Visa' and month = '2026-09'",
        total_check(when=months("2026-09", "2026-09"), account="Travel Visa"),
    ),
    Question(
        512,
        "netflix and spotify together, how much have they cost us altogether?",
        f"select sum(spend) from {T} where description in ('NETFLIX.COM', 'SPOTIFY P0A1B2')",
        total_check(merchants=("netflix.com", "spotify")),
    ),
    Question(
        513,
        "Shopping since June, posted transactions only - how much?",
        f"select sum(spend) from {T} where category = 'Shopping' and month between '2026-06' and '2026-10' and status = 'posted'",
        total_check(when=months("2026-06", "2026-10"), category="Shopping", posted_only=True),
    ),
    Question(
        514,
        "how many starbucks runs last month",
        f"select count(*) from {T} where description = 'STARBUCKS #7781' and month = '2026-10' and spend > 0",
        count_check(when=LAST_MONTH, merchants=("starbucks",)),
    ),
    Question(
        515,
        "How much was the WestJet flight?",
        f"select sum(spend) from {T} where description = 'WESTJET'",
        total_check(merchants=("westjet",)),
    ),
    Question(
        516,
        "What was our total spending last month?",
        f"select sum(spend) from {T} where month = '2026-10'",
        total_check(when=LAST_MONTH),
    ),
    Question(
        517,
        "How much did we put toward health/pharmacy stuff in Jan-Mar?",
        f"select sum(spend) from {T} where category = 'Health' and quarter = '2026-Q1'",
        total_check(when=months("2026-01", "2026-03"), category="Health"),
    ),
    Question(
        518,
        "How much money came back to us as refunds this year?",
        f"select -sum(spend) from {T} where spend < 0 and year = 2026",
        c518,
    ),
    Question(
        519,
        "How much income did we bring in during September?",
        f"select sum(amount) from {T} where category = 'Income' and month = '2026-09'",
        c519,
    ),
    Question(
        520,
        "Costco spend for October, posted only please",
        f"select sum(spend) from {T} where description like 'COSTCO WHSE%' and month = '2026-10' and status = 'posted'",
        total_check(when=LAST_MONTH, merchants=("costco whse",), posted_only=True),
    ),
    Question(
        521,
        "Excluding rent, what was our biggest spending category in Q3?",
        f"select category from {T} where quarter = '2026-Q3' and category is distinct from 'Rent' group by category order by sum(spend) desc limit 1",
        c521,
    ),
    Question(
        522,
        "Show me grocery spending month by month for this year",
        f"select month, sum(spend) from {T} where category = 'Groceries' and year = 2026 group by month",
        c522,
    ),
    Question(
        523,
        "Who are the top 3 merchants we've paid the most this year?",
        f"""select regexp_replace(regexp_replace(lower(description), ' refund$', ''), '\\s+\\S*[0-9]\\S*$', '') as merchant
            from {T} where year = 2026 and not is_transfer and category is distinct from 'Income'
            group by 1 order by sum(spend) desc limit 3""",
        c523,
    ),
    Question(
        524,
        "Whats our average monthly spend on restaraunts this year?",
        f"select sum(spend) / 10 from {T} where category = 'Dining' and month between '2026-01' and '2026-10'",
        c524,
    ),
    Question(
        525,
        "Which month had the highest gas spending?",
        f"select month from {T} where category = 'Gas' group by month order by sum(spend) desc limit 1",
        c525,
    ),
    Question(
        526,
        "What did the Hilton end up costing us once the refund came through?",
        f"select sum(spend) from {T} where description like 'HILTON HALIFAX%'",
        total_check(merchants=("hilton halifax",)),
    ),
    Question(
        527,
        "Smallest order from Pizza Delight this year?",
        f"select min(spend) from {T} where description = 'PIZZA DELIGHT' and year = 2026 and spend > 0",
        c527,
    ),
    Question(
        528,
        "how much did we spend at canadian tire in 2026",
        f"select sum(spend) from {T} where description like 'CANADIAN TIRE%' and year = 2026",
        total_check(when=THIS_YEAR, merchants=("canadian tire",)),
    ),
    Question(
        529,
        "Did we spend more on dining or on groceries in September?",
        f"select category from {T} where category in ('Dining', 'Groceries') and month = '2026-09' group by category order by sum(spend) desc limit 1",
        c529,
    ),
    Question(
        530,
        "How much more did groceries cost us in July than in August?",
        f"select sum(spend) filter (where month = '2026-07') - sum(spend) filter (where month = '2026-08') from {T} where category = 'Groceries'",
        c530,
    ),
    Question(
        531,
        "How many purchases over $100 did we make last month?",
        f"select count(*) from {T} where month = '2026-10' and spend > 100",
        c531,
    ),
    Question(
        532,
        "Add up all the visa purchases over $150 this year",
        f"select sum(spend) from {T} where account = 'Travel Visa' and year = 2026 and spend > 150",
        c532,
    ),
    Question(
        533,
        "Break down our Q2 spending by category",
        f"select category, sum(spend) from {T} where quarter = '2026-Q2' and not is_transfer and category is distinct from 'Income' group by category",
        c533,
    ),
    Question(
        534,
        "What were our top two spending categories last year?",
        f"select category from {T} where year = 2025 and not is_transfer and category is distinct from 'Income' group by category order by sum(spend) desc limit 2",
        c534,
    ),
    Question(
        535,
        "What percentage of this year's spending went to rent?",
        f"select 100 * sum(spend) filter (where category = 'Rent') / sum(spend) from {T} where year = 2026",
        c535,
    ),
    Question(
        536,
        "What's our average monthly income over the last 12 months?",
        f"select sum(amount) / 12 from {T} where category = 'Income' and month between '2025-11' and '2026-10'",
        c536,
    ),
    Question(
        537,
        "How much did we spend each quarter this year?",
        f"select quarter, sum(spend) from {T} where year = 2026 group by quarter",
        c537,
    ),
    Question(
        538,
        "Which grocery store did we shop at most often in 2026?",
        f"""select regexp_replace(lower(description), '\\s+\\S*[0-9]\\S*$', '') from {T}
            where category = 'Groceries' and year = 2026 and spend > 0
            group by 1 order by count(*) desc limit 1""",
        c538,
    ),
    Question(
        539,
        "What's the largest refund we've gotten?",
        f"select max(-spend) from {T} where spend < 0",
        c539,
    ),
    Question(
        540,
        "Between May and August, how much did we spend if you leave out groceries and dining?",
        f"select sum(spend) from {T} where month between '2026-05' and '2026-08' and coalesce(category, '') not in ('Groceries', 'Dining')",
        total_check(when=months("2026-05", "2026-08"), exclude=("Groceries", "Dining")),
    ),
]

TAGS: dict[int, str] = {i: ("everyday" if i <= 528 else "hard") for i in range(501, 541)}
