"""Spike (issue #57): what the finance pack tells the reader. Names come from the database; the
synonyms are the pack's knowledge of how people talk about money."""

from reading import Vocabulary
from spike_db import run_query

CATEGORY_WORDS = {
    "Dining": (
        "dining",
        "eat out",
        "eating out",
        "ate out",
        "restaurant",
        "restaurants",
        "takeout",
        "food out",
    ),
    "Gas": ("gas", "fuel", "fill up", "filled up", "fill-up", "fill-ups", "fill ups"),
    "Groceries": ("groceries", "grocery", "food shopping"),
    "Health": ("health", "pharmacy", "drugstore", "drug store"),
    "Income": (
        "income",
        "paycheque",
        "paycheques",
        "paycheck",
        "paychecks",
        "salary",
        "earn",
        "earned",
    ),
    "Rent": ("rent",),
    "Shopping": ("shopping",),
    "Subscriptions": ("subscriptions", "subscription", "streaming"),
    "Transfer": ("transfer", "transfers"),
    "Travel": ("travel", "trip", "trips", "flights"),
    "Utilities": ("utilities", "utility"),
}
MERCHANT_WORDS = {
    "tim hortons": ("tim's", "tims", "timmies", "tim hortons"),
    "ns power": ("power bill", "power bills", "nova scotia power", "ns power"),
    "amazon.ca": ("amazon",),
    "costco whse": ("costco",),
    "shoppers drug mart": ("shoppers",),
}
STOPWORDS = frozenset(
    {
        "the",
        "from",
        "into",
        "savings",
        "chequing",
        "you",
        "with",
        "your",
        "transfer",
        "payment",
        "thank",
        "visa",
        "unknown",
        "vendor",
        "property",
        "mgmt",
        "whse",
        "drug",
        "mart",
        "internet",
        "acme",
        "payroll",
    }
)


def vocabulary(conninfo: str) -> Vocabulary:
    def names(sql: str) -> tuple[str, ...]:
        return tuple(str(r[0]) for r in run_query(conninfo, sql)[1] if r[0] is not None)

    return Vocabulary(
        descriptions=names("select distinct description from ask.transactions order by 1"),
        categories=names("select distinct category from ask.transactions order by 1"),
        accounts=names("select distinct account from ask.transactions order by 1"),
        category_words=CATEGORY_WORDS,
        merchant_words=MERCHANT_WORDS,
        stopwords=STOPWORDS,
    )
