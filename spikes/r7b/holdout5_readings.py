# ruff: noqa: E501
"""Expected readings for HOLDOUT5, labelled after the questions and gold SQL were final.

Each entry is the reading a careful person would make. Labels agree with the gold SQL in
holdout5.py. Today is 2026-11-02; "this year" = 2026-01..2026-10; "last year" = 2025.
"""


def ms(first: str, last: str) -> list[str]:
    y1, m1 = map(int, first.split("-"))
    y2, m2 = map(int, last.split("-"))
    out: list[str] = []
    y, m = y1, m1
    while (y, m) <= (y2, m2):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


THIS_YEAR = ms("2026-01", "2026-10")
LAST_YEAR = ms("2025-01", "2025-12")


def r(kind: str, **kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "kind": kind,
        "measure": "spend",
        "n": None,
        "group_by": None,
        "categories": [],
        "merchants": [],
        "accounts": [],
        "months": None,
        "status": None,
        "excluded_categories": [],
        "excluded_merchants": [],
        "min_amount": None,
        "note": "",
    }
    unknown = set(kw) - set(base)
    assert not unknown, unknown
    base.update(kw)
    return base


EXPECTED: dict[int, dict[str, object]] = {
    501: r("total", categories=["Dining"], months=["2026-08"], note="eating out = Dining"),
    502: r(
        "total", merchants=["sobeys"], months=THIS_YEAR, note="includes the Sobeys refund in March"
    ),
    503: r(
        "count",
        categories=["Gas"],
        months=ms("2026-07", "2026-09"),
        note="fill up the car = Gas purchases; Q3 of this year",
    ),
    504: r("total", merchants=["amazon.ca"], note="all data; refund nets off"),
    505: r(
        "total", months=["2026-03"], excluded_categories=["Rent"], note="uncategorized rows stay in"
    ),
    506: r(
        "total",
        merchants=["ns power"],
        months=THIS_YEAR,
        note="power bill = NS POWER, not all Utilities",
    ),
    507: r("largest_item", categories=["Groceries"], months=["2026-07"]),
    508: r("average_item", categories=["Groceries"], months=THIS_YEAR),
    509: r(
        "total",
        merchants=["tim hortons"],
        months=ms("2026-04", "2026-06"),
        note="tims = Tim Hortons; second quarter of this year",
    ),
    510: r(
        "total", categories=["Subscriptions"], months=LAST_YEAR, note="data only has Nov-Dec 2025"
    ),
    511: r(
        "total",
        accounts=["Travel Visa"],
        months=["2026-09"],
        note="spending on the card; card payments are transfers",
    ),
    512: r("total", merchants=["netflix.com", "spotify"], note="combined, all data"),
    513: r(
        "total",
        categories=["Shopping"],
        months=ms("2026-06", "2026-10"),
        status="posted",
        note="includes the June Canadian Tire refund",
    ),
    514: r(
        "count",
        merchants=["starbucks"],
        months=["2026-10"],
        note="includes the pending Oct 30 visit",
    ),
    515: r("total", merchants=["westjet"], note="single purchase; total equals the item"),
    516: r("total", months=["2026-10"]),
    517: r("total", categories=["Health"], months=ms("2026-01", "2026-03")),
    518: r("total", measure="refunds", months=THIS_YEAR),
    519: r("total", measure="income", months=["2026-09"]),
    520: r("total", merchants=["costco whse"], months=["2026-10"], status="posted"),
    521: r(
        "largest_group",
        group_by="category",
        months=ms("2026-07", "2026-09"),
        excluded_categories=["Rent"],
    ),
    522: r("per_period", group_by="month", categories=["Groceries"], months=THIS_YEAR),
    523: r(
        "top_n",
        n=3,
        group_by="merchant",
        months=THIS_YEAR,
        note="merchant key merges refunds with purchases; rent landlord counts as a merchant",
    ),
    524: r(
        "average_period",
        categories=["Dining"],
        months=THIS_YEAR,
        note="restaraunts = Dining; divide by 10 months",
    ),
    525: r(
        "largest_period", group_by="month", categories=["Gas"], note="no period given, so all data"
    ),
    526: r("total", merchants=["hilton halifax"], note="net of the refund; answer is 0"),
    527: r("smallest_item", merchants=["pizza delight"], months=THIS_YEAR),
    528: r("total", merchants=["canadian tire"], months=THIS_YEAR, note="includes the June refund"),
    529: r(
        "outside",
        categories=["Dining", "Groceries"],
        months=["2026-09"],
        note="comparison of two categories; answer is a category name",
    ),
    530: r(
        "outside",
        categories=["Groceries"],
        months=["2026-07", "2026-08"],
        note="difference July minus August",
    ),
    531: r(
        "count", months=["2026-10"], min_amount=100, note="all purchases including rent and bills"
    ),
    532: r(
        "total",
        accounts=["Travel Visa"],
        months=THIS_YEAR,
        min_amount=150,
        note="only purchases over $150; refunds excluded",
    ),
    533: r(
        "per_group",
        group_by="category",
        months=ms("2026-04", "2026-06"),
        note="breakdown includes an uncategorized (null) group",
    ),
    534: r("top_n", n=2, group_by="category", months=LAST_YEAR),
    535: r(
        "outside",
        categories=["Rent"],
        months=THIS_YEAR,
        note="percentage: rent / all spending * 100",
    ),
    536: r(
        "average_period",
        measure="income",
        months=ms("2025-11", "2026-10"),
        note="last 12 months = Nov 2025 to Oct 2026; divide by 12",
    ),
    537: r("per_period", group_by="quarter", months=THIS_YEAR, note="Q4 holds October only"),
    538: r(
        "outside",
        categories=["Groceries"],
        months=THIS_YEAR,
        note="ranking merchants by number of purchases, not spend",
    ),
    539: r("largest_item", measure="refunds", note="all data; answer as a positive amount"),
    540: r(
        "total",
        months=ms("2026-05", "2026-08"),
        excluded_categories=["Groceries", "Dining"],
        note="uncategorized rows stay in",
    ),
}

assert sorted(EXPECTED) == list(range(501, 541))
