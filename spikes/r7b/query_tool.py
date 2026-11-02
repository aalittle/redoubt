"""Spike (issue #21): the model fills in fields; this code writes the SQL.

Model-supplied strings are only ever bound as parameters, never pasted into the SQL text.
"""

import re
from datetime import date, timedelta
from typing import Any, Literal

from data import CATEGORIES
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ACCOUNTS = ("Everyday Chequing", "High Interest Savings", "Travel Visa")

# kind -> (row filter, value expression). Values read naturally: spending is positive.
KINDS = {
    "spending": ("not is_transfer and category is distinct from 'Income'", "-amount"),
    "purchases": (
        "amount < 0 and not is_transfer and category is distinct from 'Income'",
        "-amount",
    ),
    "refunds": ("amount > 0 and not is_transfer and category is distinct from 'Income'", "amount"),
    "income": ("category = 'Income'", "amount"),
    "transfers_in": ("is_transfer and amount > 0", "amount"),
    "transfers_out": ("is_transfer and amount < 0", "-amount"),
    "all": ("true", "amount"),
}
AGGREGATES = {
    "total": "sum({v})",
    "count": "count(*)",
    "average": "avg({v})",
    "largest": "max({v})",
    "smallest": "min({v})",
}
GROUPS = {
    "month": "month",
    "quarter": "quarter",
    "year": "year",
    "category": "category",
    "merchant": "description",
    "account": "account",
}


class QueryArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    measure: Literal["total", "count", "average", "largest", "smallest", "list"]
    kind: Literal[
        "spending", "purchases", "refunds", "income", "transfers_in", "transfers_out", "all"
    ] = "spending"
    category: str | None = None
    exclude_categories: list[str] = Field(default_factory=list)
    merchant: str | None = None
    account: str | None = None
    status: Literal["posted", "pending"] | None = None
    periods: list[str] = Field(default_factory=list)
    group_by: Literal["none", "month", "quarter", "year", "category", "merchant", "account"] = (
        "none"
    )
    sort: Literal["highest", "lowest"] | None = None
    min_amount: float | None = Field(default=None, ge=0)
    top: int | None = Field(default=None, ge=1, le=100)

    @model_validator(mode="before")
    @classmethod
    def repair_category_mistakes(cls, data: Any) -> Any:
        """Fix the mistakes the model makes most, in code, instead of a costly retry.

        The model often puts a business in category. A category that does not exist is treated
        as a merchant, unless a merchant is already given. Leaving out a category that does not
        exist changes nothing, so it is dropped.
        """
        if not isinstance(data, dict):
            return data
        fixed = dict(data)
        by_lower = {name.lower(): name for name in CATEGORIES}
        category = fixed.get("category")
        if isinstance(category, str) and category != "none":
            known = by_lower.get(category.lower())
            if known:
                fixed["category"] = known
            else:
                del fixed["category"]
                fixed.setdefault("merchant", category)
        excluded = fixed.get("exclude_categories")
        if isinstance(excluded, list):
            fixed["exclude_categories"] = [
                by_lower[item.lower()]
                for item in excluded
                if isinstance(item, str) and item.lower() in by_lower
            ]
        return fixed

    @field_validator("account")
    @classmethod
    def known_account(cls, value: str | None) -> str | None:
        if value is not None and value not in ACCOUNTS:
            raise ValueError(f"unknown account {value!r}; use one of {ACCOUNTS}")
        return value


def _month_start(year: int, month: int) -> date:
    return date(year, month, 1)


def _shift_months(start: date, months: int) -> date:
    index = start.year * 12 + (start.month - 1) + months
    return date(index // 12, index % 12 + 1, 1)


def resolve_period(period: str, today: date) -> tuple[date, date]:
    """Turn a period name into inclusive dates. This code does the date maths, not the model."""
    this_month = _month_start(today.year, today.month)
    if period == "this_month":
        return this_month, today
    if period == "last_month":
        return _shift_months(this_month, -1), this_month - timedelta(days=1)
    if period == "this_year":
        return date(today.year, 1, 1), today
    if period == "last_year":
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    if match := re.fullmatch(r"last_(\d{1,2})_months", period):
        count = int(match.group(1))
        if count < 1:
            raise ValueError("last_N_months needs N of at least 1")
        return _shift_months(this_month, -count), this_month - timedelta(days=1)
    if re.fullmatch(r"\d{4}", period):
        return date(int(period), 1, 1), date(int(period), 12, 31)
    if match := re.fullmatch(r"(\d{4})-Q([1-4])", period):
        year, quarter = int(match.group(1)), int(match.group(2))
        start = date(year, 3 * quarter - 2, 1)
        return start, _shift_months(start, 3) - timedelta(days=1)
    if match := re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", period):
        start = date(int(match.group(1)), int(match.group(2)), 1)
        return start, _shift_months(start, 1) - timedelta(days=1)
    raise ValueError(
        f"unknown period {period!r}; use YYYY, YYYY-Qn, YYYY-MM, this_month, last_month, "
        "this_year, last_year, or last_N_months"
    )


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def build_sql(args: QueryArgs, today: date) -> tuple[str, list[object]]:
    """Return SQL with %s placeholders, and its bound parameters."""
    row_filter, value = KINDS[args.kind]
    conditions = [row_filter]
    params: list[object] = []

    if args.category == "none":
        conditions.append("category is null")
    elif args.category is not None:
        conditions.append("category = %s")
        params.append(args.category)
    for excluded in args.exclude_categories:
        conditions.append("category is distinct from %s")
        params.append(excluded)
    if args.merchant:
        conditions.append("description ilike %s")
        params.append(f"%{_escape_like(args.merchant)}%")
    if args.account:
        conditions.append("account = %s")
        params.append(args.account)
    if args.status:
        conditions.append("status = %s")
        params.append(args.status)

    ranges = [resolve_period(period, today) for period in args.periods]
    if ranges:
        conditions.append("(" + " or ".join("posted_on between %s and %s" for _ in ranges) + ")")
        for start, end in ranges:
            params += [start, end]
    if args.min_amount is not None:
        conditions.append(f"{value} > %s")
        params.append(args.min_amount)
    where = " and ".join(conditions)
    direction = "asc" if args.sort == "lowest" else "desc"
    # Asking for a ranking without a count means the single top row.
    top = args.top or (1 if args.sort else None)
    limit = f" limit {top}" if top else ""

    if args.measure == "list":
        return (
            f"select posted_on, description, {value} as value from ask.transactions "
            f"where {where} order by value {direction}{limit}",
            params,
        )

    aggregate = AGGREGATES[args.measure].format(v=value)
    # Several periods with no other grouping means one row per period.
    if len(ranges) > 1 and args.group_by == "none":
        whens = " ".join(f"when posted_on between %s and %s then '{p}'" for p in args.periods)
        label_params: list[object] = [d for r in ranges for d in r]
        return (
            f"select case {whens} end as period, {aggregate} as value from ask.transactions "
            f"where {where} group by 1 order by 1{limit}",
            label_params + params,
        )
    if args.group_by != "none":
        column = GROUPS[args.group_by]
        order = f"value {direction}" if top else "1"
        return (
            f"select {column} as label, {aggregate} as value from ask.transactions "
            f"where {where} group by 1 order by {order}{limit}",
            params,
        )
    return f"select {aggregate} as value from ask.transactions where {where}", params
