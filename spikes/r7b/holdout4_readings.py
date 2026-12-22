# ruff: noqa: E501
"""Spike (issue #57): hand-labelled readings of the fourth held-out set, written blind to the reader.

Each entry is the reading a careful person would make of the question, using its gold SQL as the
answer key. Today is 2026-11-02; "this year" with no end given means 2026-01 to 2026-10.
"""


def _span(start: str, end: str) -> list[str]:
    """Every "YYYY-MM" from start to end, inclusive."""
    year, month = (int(part) for part in start.split("-"))
    last_year, last_month = (int(part) for part in end.split("-"))
    months: list[str] = []
    while (year, month) <= (last_year, last_month):
        months.append(f"{year:04d}-{month:02d}")
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return months


THIS_YEAR = _span("2026-01", "2026-10")


def _r(
    kind: str,
    categories: list[str] | None = None,
    merchants: list[str] | None = None,
    months: list[str] | None = None,
    status: str | None = None,
    excluded_categories: list[str] | None = None,
) -> dict[str, object]:
    return {
        "kind": kind,
        "categories": categories or [],
        "merchants": merchants or [],
        "months": months,
        "status": status,
        "excluded_categories": excluded_categories or [],
    }


EXPECTED: dict[int, dict[str, object]] = {
    401: _r("total", categories=["Groceries"], months=["2026-10"]),
    402: _r("total", merchants=["tim hortons"], months=["2026-10"]),
    403: _r("count", merchants=["starbucks"], months=["2026-09"]),
    404: _r("total", merchants=["netflix.com"], months=THIS_YEAR),
    405: _r("total", categories=["Rent"]),
    406: _r("total", categories=["Gas"], months=_span("2026-06", "2026-08")),
    407: _r("total", merchants=["costco whse"], months=_span("2026-01", "2026-06")),
    408: _r("other", categories=["Travel"], months=THIS_YEAR),
    409: _r("total", categories=["Health"], months=_span("2026-07", "2026-09")),
    410: _r("total", categories=["Utilities"], months=["2026-03"]),
    411: _r("count", categories=["Groceries"], months=["2026-05"]),
    412: _r("total", merchants=["spotify"], months=_span("2025-01", "2025-12")),
    413: _r("total", merchants=["amazon.ca"], months=["2026-07"]),
    414: _r("total", categories=["Dining"], months=_span("2026-08", "2026-09")),
    415: _r("largest_item", categories=["Groceries"], months=["2026-10"]),
    416: _r("total", months=["2026-09"]),
    417: _r("total", merchants=["shoppers drug mart"], months=THIS_YEAR),
    418: _r("count", categories=["Gas"], months=["2026-10"]),
    419: _r("total", merchants=["esso"], months=_span("2026-06", "2026-08")),
    420: _r("total", merchants=["bell internet"], months=THIS_YEAR),
    421: _r("largest_period", categories=["Groceries"], months=THIS_YEAR),
    422: _r("average_period", categories=["Dining"], months=THIS_YEAR, status="posted"),
    423: _r("total", months=THIS_YEAR),
    424: _r("total", categories=["Shopping"], months=THIS_YEAR),
    425: _r("other"),
    426: _r("other", categories=["Dining"], status="posted"),
    427: _r("compare", categories=["Dining", "Gas"], months=_span("2026-01", "2026-06")),
    428: _r("compare", categories=["Groceries"], months=["2026-04", "2026-05"]),
    429: _r("total", months=["2026-10"], status="posted", excluded_categories=["Rent"]),
    430: _r("top_n", months=THIS_YEAR, excluded_categories=["Rent"]),
    431: _r("other", merchants=["canadian tire"], months=THIS_YEAR),
    432: _r("average_item", merchants=["costco whse"], months=THIS_YEAR),
    433: _r("per_period", categories=["Gas"], months=_span("2026-06", "2026-08")),
    434: _r("total", categories=["Transfer"], months=THIS_YEAR),
    435: _r("total", status="pending"),
    436: _r("other", categories=["Groceries"], months=THIS_YEAR),
    437: _r("total", merchants=["hilton halifax"]),
    438: _r("average_period", categories=["Utilities"], months=THIS_YEAR),
    439: _r("largest_group", months=["2026-10"], status="posted"),
    440: _r("total", months=["2026-09"]),
}

assert len(EXPECTED) == 40
