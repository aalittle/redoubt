"""Spike: 12 more held-out questions, written blind to the system they will test.

Never use these to tune anything. They run once, at the end. If they fail, a retry needs new
held-out questions, not another look at these.

Today is frozen at 2026-11-02. Spending means rows that are not transfers and not income.
"""

from collections import Counter, defaultdict
from decimal import Decimal

from data import Row
from questions import Cells, Question, T


def is_spending(r: Row) -> bool:
    return not r.is_transfer and r.category != "Income"


def in_month(r: Row, year: int, month: int) -> bool:
    return (r.posted_on.year, r.posted_on.month) == (year, month)


def add_up(amounts: list[Decimal]) -> Decimal:
    result = Decimal(0)
    for amount in amounts:
        result += amount
    return result


def h201(rows: list[Row]) -> Cells:
    amounts = [
        r.amount
        for r in rows
        if in_month(r, 2026, 10) and r.description in ("AMAZON.CA", "CANADIAN TIRE")
    ]
    return [[add_up(amounts)]]


def h202(rows: list[Row]) -> Cells:
    months = (6, 7, 8)
    return [
        [
            len(
                [
                    r
                    for r in rows
                    if r.category == "Gas"
                    and r.posted_on.year == 2026
                    and r.posted_on.month in months
                ]
            )
        ]
    ]


def h203(rows: list[Row]) -> Cells:
    bills = [r.amount for r in rows if r.description == "NS POWER" and r.posted_on.year == 2026]
    return [[add_up(bills) / len(bills)]]


def h204(rows: list[Row]) -> Cells:
    starbucks = tims = Decimal(0)
    for r in rows:
        if r.posted_on.year != 2026:
            continue
        if r.description.startswith("STARBUCKS"):
            starbucks -= r.amount
        elif r.description.startswith("TIM HORTONS"):
            tims -= r.amount
    return [["TIM HORTONS #3301" if tims > starbucks else "STARBUCKS #7781"]]


def h205(rows: list[Row]) -> Cells:
    spent: dict[str | None, Decimal] = defaultdict(Decimal)
    for r in rows:
        if is_spending(r) and in_month(r, 2026, 10):
            spent[r.category] -= r.amount
    ranked = sorted(spent.items(), key=lambda pair: pair[1], reverse=True)
    return [[name] for name, _ in ranked[:3]]


def h206(rows: list[Row]) -> Cells:
    outgoing = [
        r.amount
        for r in rows
        if r.account_kind == "checking"
        and not r.is_transfer
        and r.amount < 0
        and in_month(r, 2026, 9)
    ]
    return [[add_up(outgoing)]]


def h207(rows: list[Row]) -> Cells:
    this_year = [r for r in rows if r.posted_on.year == 2026]
    pay = add_up([r.amount for r in this_year if r.description == "ACME PAYROLL"])
    spent = add_up([-r.amount for r in this_year if is_spending(r)])
    return [[pay - spent]]


def h208(rows: list[Row]) -> Cells:
    by_month: dict[int, Decimal] = defaultdict(Decimal)
    for r in rows:
        if is_spending(r) and r.posted_on.year == 2026:
            by_month[r.posted_on.month] -= r.amount
    return [[len([value for value in by_month.values() if value > 4200])]]


def h209(rows: list[Row]) -> Cells:
    biggest = min((r for r in rows if r.category == "Dining"), key=lambda r: r.amount)
    return [[biggest.description, biggest.amount]]


def h210(rows: list[Row]) -> Cells:
    groceries = [r for r in rows if r.category == "Groceries"]
    september = add_up([-r.amount for r in groceries if in_month(r, 2026, 9)])
    august = add_up([-r.amount for r in groceries if in_month(r, 2026, 8)])
    return [[september - august]]


def h211(rows: list[Row]) -> Cells:
    monthly = [
        add_up(
            [
                r.amount
                for r in rows
                if is_spending(r) and r.category != "Rent" and in_month(r, 2026, month)
            ]
        )
        for month in (8, 9, 10)
    ]
    return [[add_up(monthly) / len(monthly)]]


def h212(rows: list[Row]) -> Cells:
    days = Counter(
        r.posted_on.strftime("%A")
        for r in rows
        if r.category == "Dining" and r.posted_on.year == 2026
    )
    return [[days.most_common(1)[0][0]]]


NOT_SPENDING = "not is_transfer and category is distinct from 'Income'"
YEAR_2026 = "posted_on between '2026-01-01' and '2026-12-31'"

HOLDOUT2 = [
    Question(
        201,
        "What did Amazon and Canadian Tire cost me between them last month?",
        f"select sum(amount) from {T} "
        "where (description ilike '%amazon%' or description ilike '%canadian tire%') "
        "and posted_on between '2026-10-01' and '2026-10-31'",
        h201,
    ),
    Question(
        202,
        "how many times did i fill up the car from june through august this year",
        f"select count(*) from {T} where category = 'Gas' "
        "and posted_on between '2026-06-01' and '2026-08-31'",
        h202,
    ),
    Question(
        203,
        "What does power cost me in a typical month? Just average my NS Power bills this year.",
        f"select avg(amount) from {T} where description ilike '%ns power%' and {YEAR_2026}",
        h203,
    ),
    Question(
        204,
        "Have I spent more at Tim's or at Starbucks so far this year?",
        f"select description from {T} "
        "where (description ilike '%tim hortons%' or description ilike '%starbucks%') "
        f"and {YEAR_2026} group by description order by sum(amount) asc limit 1",
        h204,
    ),
    Question(
        205,
        "What were my three biggest spending categories last month?",
        f"select category from {T} where {NOT_SPENDING} "
        "and posted_on between '2026-10-01' and '2026-10-31' "
        "group by category order by sum(amount) asc limit 3",
        h205,
    ),
    Question(
        206,
        "Leaving aside transfers, how much money left my chequing account this past September?",
        f"select sum(amount) from {T} where account = 'Everyday Chequing' and not is_transfer "
        "and amount < 0 and posted_on between '2026-09-01' and '2026-09-30'",
        h206,
    ),
    Question(
        207,
        "So far this year, how much more have my paycheques brought in than I've spent? Take "
        "refunds off my spending and leave transfers out of it.",
        f"select sum(amount) from {T} where not is_transfer and {YEAR_2026}",
        h207,
    ),
    Question(
        208,
        "In how many months this year did my spending go over $4,200, rent included and refunds "
        "taken off?",
        "select count(*) from ("
        f"select date_trunc('month', posted_on) from {T} where {NOT_SPENDING} and {YEAR_2026} "
        "group by 1 having sum(amount) < -4200) as heavy_months",
        h208,
    ),
    Question(
        209,
        "What's the biggest single dining charge I've ever had, and where was it?",
        f"select description, amount from {T} where category = 'Dining' "
        "order by amount asc limit 1",
        h209,
    ),
    Question(
        210,
        "How much more did I spend on groceries in September than in August this year?",
        "select sum(amount) filter (where posted_on between '2026-08-01' and '2026-08-31') "
        "- sum(amount) filter (where posted_on between '2026-09-01' and '2026-09-30') "
        f"from {T} where category = 'Groceries'",
        h210,
    ),
    Question(
        211,
        "Rent aside, what did my spending average per month across August, September and October "
        "this year, with refunds taken off?",
        f"select sum(amount) / 3 from {T} where {NOT_SPENDING} "
        "and category is distinct from 'Rent' "
        "and posted_on between '2026-08-01' and '2026-10-31'",
        h211,
    ),
    Question(
        212,
        "What day of the week do I eat out on most, going by how many dining charges I've had "
        "this year?",
        f"select trim(to_char(posted_on, 'Day')) from {T} where category = 'Dining' "
        f"and {YEAR_2026} group by 1 order by count(*) desc limit 1",
        h212,
    ),
]
