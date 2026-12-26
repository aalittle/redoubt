"""Read a spending question in code, and build its SQL from the reading alone.

Ported from the spike (#57, spikes/r7b/reading.py and route57.py) and extended with a measure
(spending, refunds, income), a minimum amount, and explicit fields for how many and how to group.
The spike found code reads names and months reliably, and goes wrong on the kind of answer and on
qualifiers. So every field is shown to the person, defaults included, and they can correct it.

Nothing here guesses a name or a period. What the reader can't read goes into `missing`, and the
question is declined with the reading so far. The one default is the kind of answer: "total" when
no words say otherwise, marked as a default so the person can see it was assumed.

The SQL is built from the `FinanceReading` fields and nothing else: no text from the question
reaches it. Values come from the database's own names or from checked corrections, and are
quoted. It still runs only as the read role, through query isolation (rule 3 in CLAUDE.md).
"""

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from difflib import get_close_matches
from typing import Literal, get_args

from household_finance.days import (
    MONTH_WORD,
    MONTHS,
    NUMBERS,
    Days,
    NoSuchDay,
    parse_days,
    read_days,
)
from household_finance.shapes import (
    CANT,
    HIDDEN,
    SHARE,
    SPENT,
    NotRead,
    Period,
    Side,
    is_difference,
    is_left_over,
    read_difference,
    read_left_over,
    read_share,
)
from household_finance.splits import SHOWN_NAME
from household_finance.stores import STORE_SQL, Same, group_stores, store_name
from household_finance.trip_names import Means, read_trips
from redoubt.reading import CorrectionError, Reading, ReadingField, ReadingUnavailable, Source
from redoubt.tools import ToolResult

Kind = Literal[
    "total",
    "count",
    "average_item",
    "average_period",
    "largest_item",
    "smallest_item",
    "top_n",
    "largest_group",
    "largest_period",
    "per_period",
    "per_group",
    "difference",
    "share",
    "left_over",
]
Measure = Literal["spend", "refunds", "income"]
Status = Literal["posted", "pending"]
GroupBy = Literal["category", "merchant", "month", "quarter"]
Whole = Literal["spending", "income", "categories", "merchants", "accounts"]

KIND_HELP: dict[str, str] = {
    "total": "one total",
    "count": "how many",
    "average_item": "average of one purchase",
    "average_period": "average per month",
    "largest_item": "the single biggest purchase",
    "smallest_item": "the single smallest purchase",
    "top_n": "the top few, by money",
    "largest_group": "which one category or merchant had the most",
    "largest_period": "which one month or quarter had the most",
    "per_period": "one total per month or quarter",
    "per_group": "one total per category or merchant",
    "difference": "this, minus what it is compared with",
    "share": "this, as a percentage of a larger total",
    "left_over": "income minus spending",
}
MEASURE_HELP = {
    "spend": "spending (purchases minus refunds)",
    "refunds": "refunds (money in that is not income, a transfer, or paid into savings)",
    "income": "income",
}
GROUPED: frozenset[str] = frozenset({"top_n", "largest_group", "per_group"})
RANKED: frozenset[str] = frozenset({"top_n", "largest_group"})
BY_PERIOD: frozenset[str] = frozenset({"per_period", "largest_period"})
SHAPES: frozenset[str] = frozenset({"difference", "share", "left_over"})  # two totals each
MAX_N = 50
MAX_AMOUNT = Decimal("1000000000")
CENT = Decimal("0.01")

FIELD_HELP: dict[str, str] = {
    "kind": " | ".join(get_args(Kind)),
    "measure": " | ".join(get_args(Measure)),
    "categories": "comma-separated category names, or 'any'",
    "merchants": "comma-separated merchant names, or 'any'",
    "accounts": "comma-separated account names, or 'any'",
    "trips": "comma-separated names of trips or projects, or 'any'",
    "months": "YYYY-MM..YYYY-MM, a comma-separated list of YYYY-MM, or 'all'",
    "status": "posted | pending | any",
    "excluded_categories": "comma-separated category names, or 'none'",
    "excluded_merchants": "comma-separated merchant names, or 'none'",
    "days": "YYYY-MM-DD..YYYY-MM-DD, one day, or 'none'",
    "min_amount": "a number (only purchases over it), or 'none'",
    "max_amount": "a number (only purchases under it), or 'none'",
    "n": f"how many to list, 1 to {MAX_N}",
    "group_by": " | ".join(get_args(GroupBy)),
    "against": "what to compare with: names, months or days, as in the fields above",
    "share_of": " | ".join(get_args(Whole)),
}

# ---- vocabulary --------------------------------------------------------------------------------

EATING_OUT = (
    "dining",
    "eat out",
    "eating out",
    "ate out",
    "restaurant",
    "restaurants",
    "takeout",
    "food out",
)
CATEGORY_WORDS: dict[str, tuple[str, ...]] = {
    "Dining": EATING_OUT,
    "Restaurants": EATING_OUT,
    "Gas": ("gas", "fuel", "fill up", "filled up", "fill-up", "fill-ups", "fill ups"),
    "Groceries": ("grocery shopping", "groceries", "grocery", "food shopping"),
    "Health": ("health", "pharmacy", "drugstore", "drug store"),
    "Rent": ("rent",),
    "Shopping": ("shopping",),
    "Subscriptions": ("subscriptions", "subscription", "streaming"),
    "Transfer": ("transfer", "transfers"),
    "Travel": ("travel", "flights"),  # not "trip": a Costco trip is not travel
    "Utilities": ("utilities", "utility"),
}
MERCHANT_WORDS: dict[str, tuple[str, ...]] = {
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


# Words too common to stand for a merchant on their own. A store's first word becomes a short name
# for it ("starbucks"), but real store names start with "This", "Best", "Home", "Each", and those
# words turn up in questions that name no store at all (#73).
COMMON_WORDS = frozenset(
    """
    about after again also always another average away back been before best better between big
    biggest both bought came cash cost costs could daily dear each even ever every few first
    food free from full gift give good great half have here high home house into just keep kind
    last least less like little long look made main make many month monthly months more most
    much must near need never next nice nothing often once only open other over paid part past
    place plus pretty real right same shop shops since small some spend spending spent still
    store stores such take than that them then there these they thing things this those three
    through time times top total twice under until very want week weekly weeks well were what
    when where which while whole will with within worth would year yearly years your
    """.split()  # noqa: SIM905 -- a word list reads better as a block of text
)


@dataclass(frozen=True)
class SetAside:
    """One row that no total counts: a person left it out, or hasn't said yet what it is. Read with
    the names, so that an answer can say which of them it would have counted."""

    day: date
    description: str
    category: str | None
    account: str
    status: str
    amount: Decimal  # as the bank has it: money out is negative
    waiting: bool = False  # money in that waits for a person's answer (ADR 0049)
    trip: str | None = None


@dataclass(frozen=True)
class Vocabulary:
    """Names from the database, and the pack's words for them."""

    merchants: dict[str, tuple[str, ...]]  # store -> every description that means it (stores.py)
    categories: tuple[str, ...]
    accounts: tuple[str, ...]
    left_out: tuple[str, ...] | None = ()  # categories left out of totals; None if unknown
    similar: Mapping[str, tuple[str, ...]] = field(default_factory=dict[str, tuple[str, ...]])
    set_aside: tuple[SetAside, ...] | None = ()  # single rows left out of totals; None if unknown
    trips: tuple[str, ...] = ()  # trips and projects, by the names a person gave them

    @classmethod
    def from_names(
        cls,
        descriptions: list[str],
        categories: list[str],
        accounts: list[str],
        left_out: Sequence[str] | None = (),
        set_aside: Sequence[SetAside] | None = (),
        same: Sequence[Same] = (),
        trips: Sequence[str] = (),
    ) -> "Vocabulary":
        stores = group_stores(descriptions, same)
        return cls(
            merchants=stores.spellings,
            similar=stores.similar,
            categories=tuple(sorted(categories)),
            accounts=tuple(sorted(accounts)),
            left_out=None if left_out is None else tuple(sorted(left_out)),
            set_aside=None if set_aside is None else tuple(set_aside),
            trips=tuple(sorted(trips)),
        )

    def written(self, store: str) -> list[str]:
        """The names the bank uses for a store, without the numbers."""
        return sorted({store_name(d) for d in self.merchants.get(store, (store,))})


# ---- the reading -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Against:
    """The other side of a difference. It is the reading itself, but for what is given here."""

    categories: tuple[str, ...] | None = None
    merchants: tuple[str, ...] | None = None
    accounts: tuple[str, ...] | None = None
    months: tuple[str, ...] | None = None
    days: Days | None = None


@dataclass
class FinanceReading:
    kind: str = "total"
    measure: str = "spend"
    categories: list[str] = field(default_factory=lambda: [])
    merchants: list[str] = field(default_factory=lambda: [])  # merchant keys
    accounts: list[str] = field(default_factory=lambda: [])
    trips: list[str] = field(default_factory=lambda: [])
    months: list[str] | None = None  # 'YYYY-MM'; None means all dates
    days: Days | None = None  # instead of months, when the period is not whole months
    status: str | None = None  # None means posted and pending
    excluded_categories: list[str] = field(default_factory=lambda: [])
    excluded_merchants: list[str] = field(default_factory=lambda: [])
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    n: int | None = None
    group_by: str | None = None
    against: Against | None = None  # for a difference
    share_of: str | None = None  # for a share: which of its own names the larger total keeps
    period_text: str = ""  # the question's words for the period, shown next to the months
    sources: dict[str, Source] = field(default_factory=lambda: {})
    # Reasons not to answer, each tied to the field that would clear it, or to "" when only a
    # correction of any field (the person confirming the reading) clears it.
    problems: list[tuple[str, str]] = field(default_factory=lambda: [])


ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
UNREAD_PERIODS = re.compile(
    r"\b(since|recently|lately|week|weekend|holidays?|christmas|spring|fall|autumn|winter|"
    r"yesterday|today|tonight|past few|couple of months)\b"
)


THE_MONTH_MAY = re.compile(
    r"\b(?:in|for|during|of|this|last|since|through|until|to|from|and|than) may\b"
)
LONG_MONTHS = [name for name in MONTHS if len(name) > 4]


def _months_between(start: tuple[int, int], end: tuple[int, int]) -> list[str]:
    y, m = start
    out: list[str] = []
    while (y, m) <= end:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _back(today: date, months: int) -> tuple[int, int]:
    index = today.year * 12 + (today.month - 1) - months
    return index // 12, index % 12 + 1


def months_back(today: date, count: int) -> list[str]:
    """The last `count` months, oldest first. The last one is today's, and not over yet."""
    return _months_between(_back(today, count - 1), (today.year, today.month))


def _year_of(month: int, text: str, today: date) -> int:
    """A month named without a year is the most recent one, today's month included."""
    found = re.search(r"\b(20\d\d)\b", text)
    if found:
        return int(found.group(1))
    if "last year" in text:
        return today.year - 1
    return today.year if month <= today.month else today.year - 1


def read_period(question: str, today: date) -> tuple[list[str] | None, str, str | None]:
    """(months, the words that named them, a reason the period could not be read)."""
    q = question.lower()
    # "Janurary to June" must not become June.
    for word in re.findall(r"[a-z]{5,}", q):
        if word not in MONTHS and get_close_matches(word, LONG_MONTHS, 1, 0.85):
            return None, "", f"could not read '{word}' as a month"
    last_full = _back(today, 1)
    year_match = re.search(r"\b(20\d\d)\b", q)

    def year_months(year: int) -> list[str]:
        # This year runs through the current month, so far: on Dec 22, December counts (#73).
        end = (today.year, today.month) if year == today.year else (year, 12)
        return _months_between((year, 1), end)

    if m := re.search(r"\b(?:q([1-4])|(first|second|third|fourth) quarter)\b", q):
        quarter = int(m.group(1)) if m.group(1) else ORDINALS[m.group(2)]
        if year_match:
            year = int(year_match.group(1))
        else:
            year = today.year - 1 if "last year" in q else today.year
        start = (quarter - 1) * 3 + 1
        return _months_between((year, start), (year, start + 2)), m.group(0), None
    if m := re.search(r"\b(first|second) half\b", q):
        year = int(year_match.group(1)) if year_match else today.year
        if not year_match and "last year" in q:
            year = today.year - 1
        start = 1 if m.group(1) == "first" else 7
        return _months_between((year, start), (year, start + 5)), m.group(0), None
    if listed := re.search(rf"({MONTH_WORD}),\s*({MONTH_WORD}),?\s*and\s*({MONTH_WORD})", q):
        names = [MONTHS[listed.group(i)] for i in (1, 2, 3)]
        year = _year_of(names[-1], q, today)
        return [f"{year:04d}-{n:02d}" for n in names], listed.group(0), None
    if m := re.search(
        rf"\b({MONTH_WORD})\s+(20\d\d)\s*(?:to|through|thru|until|-)\s*({MONTH_WORD})\s+(20\d\d)\b",
        q,
    ):
        first = (int(m.group(2)), MONTHS[m.group(1)])
        last = (int(m.group(4)), MONTHS[m.group(3)])
        if first > last:
            return None, "", f"the period '{m.group(0)}' ends before it starts"
        return _months_between(first, last), m.group(0), None
    if m := re.search(
        rf"\b(from |between )?({MONTH_WORD})\s*(to|through|thru|until|and|-)\s*({MONTH_WORD})\b", q
    ):
        first, last = MONTHS[m.group(2)], MONTHS[m.group(4)]
        year = _year_of(last, q, today)
        # 'November to February' crosses the new year: it starts the year before it ends.
        start_year = year - 1 if first > last else year
        if m.group(3) == "and" and not m.group(1):  # 'August and September': just those two
            return (
                sorted({f"{start_year:04d}-{first:02d}", f"{year:04d}-{last:02d}"}),
                m.group(0),
                None,
            )
        return _months_between((start_year, first), (year, last)), m.group(0), None
    if m := re.search(
        rf"\b(?:up )?(?:through|thru|until|up to)(?: the end of)? ({MONTH_WORD})\b", q
    ):
        last = MONTHS[m.group(1)]
        year = _year_of(last, q, today)
        return _months_between((year, 1), (year, last)), m.group(0), None
    if m := re.search(
        r"\b(?:last|past|previous) (\d+|one|two|three|four|five|six|twelve) months\b", q
    ):
        n = int(m.group(1)) if m.group(1).isdigit() else NUMBERS[m.group(1)]
        return _months_between(_back(today, n), last_full), m.group(0), None
    # 'last year' alone is the previous calendar year (below); 'the last year' is 12 months.
    rolling = re.search(r"\b(?:the )?(?:past|last) (?:12 months|twelve months|year)\b", q)
    if rolling and not (
        "last year" in rolling.group(0) and "the last year" not in q and "past year" not in q
    ):
        return _months_between(_back(today, 12), last_full), rolling.group(0), None
    if m := re.search(r"\b(?:last|previous|this past) month\b", q):
        return _months_between(last_full, last_full), m.group(0), None
    if m := re.search(r"\bthis month\b", q):
        return [f"{today.year:04d}-{today.month:02d}"], m.group(0), None
    if m := re.search(r"\b(?:the |this )?summer\b", q):
        return _months_between((today.year, 6), (today.year, 8)), m.group(0), None
    mentions = [
        (MONTHS[w], y)
        for w, y in re.findall(rf"\b({MONTH_WORD})(?:\s+(20\d\d))?\b", q)
        if w != "may" or y or THE_MONTH_MAY.search(q)
    ]
    if len({month for month, _ in mentions}) > 1:
        found = sorted(
            {
                f"{int(y) if y else _year_of(month, q, today):04d}-{month:02d}"
                for month, y in mentions
            }
        )
        return found, "", None
    if m := re.search(rf"\b(?:this past |last |in )?({MONTH_WORD})(?:\s+(20\d\d))?\b", q):
        # 'may' is also a verb: only read it as a month next to 'in' or a year.
        word = m.group(1)
        if word != "may" or m.group(2) or THE_MONTH_MAY.search(q):
            month = MONTHS[word]
            year = int(m.group(2)) if m.group(2) else _year_of(month, q, today)
            return [f"{year:04d}-{month:02d}"], m.group(0), None
    if m := re.search(r"\blast year\b", q):
        return year_months(today.year - 1), m.group(0), None
    if m := re.search(r"\b(?:so far )?this year\b|\byear to date\b|\bso far\b", q):
        return year_months(today.year), m.group(0), None
    if year_match:
        return year_months(int(year_match.group(1))), year_match.group(0), None
    if m := UNREAD_PERIODS.search(q):
        return None, "", f"could not read the period '{m.group(0)}'"
    return None, "", None


def _has(phrase: str, text: str) -> bool:
    return re.search(rf"(?<![a-z]){re.escape(phrase)}(?![a-z])", text) is not None


EXCLUDE = re.compile(
    r"(?:not counting|not including|besides|leaving out|leave out|leaving aside|excluding|"
    r"except(?: for)?|"
    r"but not(?: at)?|not at|"
    r"other than|apart from|aside from|outside of|without|ignoring|minus)\s+([a-z' ]+?)"
    r"(?=[,.?;]|$| and | or | in | for | this| last| during)"
)
EXCLUDE_AFTER = re.compile(
    r"\b([a-z]+) (?:aside|excluded|not included)\b|\bleav(?:e|ing) ([a-z']+(?: [a-z']+)?) out\b"
)


# Words that name nothing themselves. In "groceries and how much was it", what follows "and" is not
# a name the reader missed. Any other word in a list is.
NOT_A_NAME = (COMMON_WORDS - {"cash", "food", "gift", "home", "house"}) | frozenset(
    """
    a an all altogether and any are as at be bill but buy by can card category categories
    charge charges combined count counted did do does everything excluded for go got had
    has how i i've if in included including into is it it's its largest may me merchant merchants my
    no not of off on or our payment payments pending plus posted purchase purchases quarter
    quarters refund refunds return returns share so stuff sum taken the to together too
    total totals transaction transactions up us was we went who whose why
    spring summer fall autumn winter christmas holiday holidays weekend weekends today yesterday
    recently lately actually amount amounts approximately cleared counting date gone husband net
    ok okay overall partner really roughly spouse wife
    """.split()  # noqa: SIM905
    + list(MONTHS)
)
PLACEHOLDER = HIDDEN
LISTED = "is listed with a name, but it is not a known name"
_WORD_JOIN = r"(?:\band/or\b|\bas well as\b|\bwith\b|\band\b|\bor\b|\bplus\b|[&/;])"
# Only one way to match each space. With two, a list of 25 names would take minutes to read.
_JOIN = rf"\s*(?:,\s*(?:{_WORD_JOIN}\s*)?|{_WORD_JOIN}\s*)"
_SMALL = r"(?:(?:on|at|for|in|my|the|our|any|a|an)\s+)*"
NAME_LIST = rf"{PLACEHOLDER}(?:{_JOIN}{_SMALL}{PLACEHOLDER})*"
# One item of a list runs to the next join, or to a word that starts another part of the question.
_ENDS = (
    r"(?:in|on|at|for|from|during|this|last|since|between|by|per|each|over|under|and|or|plus|with"
    r"|using|excluding|except|without|not|minus|but|as)"
)
# The space between words is required. If it were optional, a long word could be split in endless
# ways and the search would never finish.
_ITEM_WORD = rf"(?!{_ENDS}\b)[\w'-]+(?![\w'-])"
_ITEM = rf"{_ITEM_WORD}(?:\s+{_ITEM_WORD}){{0,7}}"
ITEM_AFTER_NAME = re.compile(rf"{PLACEHOLDER}{_JOIN}{_SMALL}(?=({_ITEM}))")
# Away from a name, "with" and ";" mostly start something else: "with refunds taken off".
ITEM_AFTER_JOIN = re.compile(rf"(?:\b(?:and|or|plus|as well as)\b|[&/])\s*{_SMALL}(?=({_ITEM}))")
ITEM_BEFORE_NAME = re.compile(rf"(?<![\w'-])({_ITEM}){_JOIN}{_SMALL}{PLACEHOLDER}")
# Words that start an instruction or another question after a name: "groceries, broken down by".
OPENER = re.compile(
    r"(?:how|what|which|when|where|who|why|please|thanks?|tell|show (?:me|us)|give|list|split|"
    r"broken|break|grouped?|sort(?:ed)?|leav(?:e|ing)|ignor(?:e|ing)|except|excluding|apart|aside|"
    r"other than|without|minus|not|but|i|we|did|do|does|is|are|was|were|can|could)\b"
)
PLAIN_NUMBER = re.compile(r"q[1-4]|\d+(?:st|nd|rd|th)?")  # not 401k or 7-up
SIDE_BY_SIDE = re.compile(rf"({PLACEHOLDER})(?:'s)?\s+({PLACEHOLDER})")
NOT_THIS = re.compile(
    rf"\b(?:not|isn't|aren't|never)\s+(?:(?:an?|any|in|on|from|my)\s+)*{PLACEHOLDER}"
)
LEFT_OUT_AFTER = re.compile(
    rf"\bleav(?:e|ing) ({NAME_LIST}) out\b|({NAME_LIST}) (?:aside|excluded|not included|left out)\b"
)
# As the last word of a name these are too general for their singular to mean that name: "my phone
# bill" is not about a category called Bills.
ONLY_PLURAL = frozenset({"bills", "cards", "charges", "costs", "fees", "kids", "payments", "trips"})


def word_forms(word: str) -> set[str]:
    """A word with its likely singular and plural. A form that isn't English does no harm: nobody
    types it."""
    forms = {word}
    if word.endswith("ies") and len(word) > 4:
        forms |= {word[:-3] + "y", word[:-1]}  # groceries, movies
    elif re.search(r"(?:s|x|ch|sh)es$", word):
        forms |= {word[:-2], word[:-1]}
    elif word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        forms.add(word[:-1])
    elif re.search(r"[^aeiou]y$", word):
        forms.add(word[:-1] + "ies")
    else:
        forms.add(word + ("es" if re.search(r"(?:s|x|ch|sh)$", word) else "s"))
    return forms


def _category_pattern(name: str, *, exact: bool) -> str:
    """The name as people type it: "&" or "and", any dash or none, and the last word singular or
    plural unless `exact`. A comma or full stop never joins two words of a name: "car, insurance"
    is two names."""
    words = list(re.finditer(r"&|[^\W_]+(?:'[^\W_]+)*", name))
    if not words:
        return re.escape(name)
    pattern, end = "", 0
    for at, m in enumerate(words):
        word = m.group(0)
        forms = {word}
        if not exact and at == len(words) - 1 and not (at == 0 and word in ONLY_PLURAL):
            forms = word_forms(word)
        piece = "(?:" + "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True)) + ")"
        if word in ("&", "and"):
            piece = "(?:&|and)"
        if at:
            as_written = re.escape(name[end : m.start()])
            some = "*" if "&" in (word, words[at - 1].group(0)) else "+"
            pattern += rf"(?:[\s/:()+\u2013\u2014-]{some}|{as_written})"
        pattern += piece
        end = m.end()
    if name == "other":  # "other things", "other than": the name only where nothing follows it
        pattern += (
            r"(?=\s*(?:$|[?.,!;&/]|(?:category|in|on|at|with|per|for|during|this|last|and|or|since"
            r"|from|so|over|between|by|each|through|spending|purchases)\b))"
        )
    return rf"(?<!\w){pattern}(?!\w)"


def _store_starts(vocab: Vocabulary) -> dict[str, str]:
    """ "whole foods" for "whole foods market": the first words of a store's name, where they are
    enough to tell it from every other store."""
    starts: dict[str, set[str]] = {}
    for key in vocab.merchants:
        words = key.split()
        for size in range(2, len(words)):
            last = words[size - 1]
            if len(last) >= 3 and last.isalpha() and last not in NOT_A_NAME:
                starts.setdefault(" ".join(words[:size]), set()).add(key)
    return {start: next(iter(keys)) for start, keys in starts.items() if len(keys) == 1}


def _spans(vocab: Vocabulary, text: str) -> list[tuple[int, int, str, str]]:
    """Where the text names an account, a category, or a merchant in full: (start, end, field,
    name). Names can't share words: the longest wins, and at the same length a category's own
    name beats its plural, which beats a word that only suggests it."""
    found: list[tuple[int, int, int, str, str]] = []  # (-length, rank, start, field, name)

    def look(pattern: str, rank: int, field_name: str, name: str) -> None:
        for m in re.finditer(pattern, text):
            found.append((m.start() - m.end(), rank, m.start(), field_name, name))

    for account in vocab.accounts:
        look(rf"(?<![a-z]){re.escape(account.lower())}(?![a-z])", 0, "accounts", account)
    for category in vocab.categories:
        look(_category_pattern(plain(category), exact=True), 1, "categories", category)
        look(_category_pattern(plain(category), exact=False), 2, "categories", category)
        for word in CATEGORY_WORDS.get(category, ()):
            look(rf"(?<![a-z]){re.escape(word)}(?![a-z])", 3, "categories", category)
    for key in vocab.merchants:
        for name in (key, *MERCHANT_WORDS.get(key, ())):
            if " " in name:  # one word could be anything, so those are looked for afterwards
                look(rf"(?<![a-z]){re.escape(name)}(?![a-z])", 4, "merchants", key)

    for start, key in _store_starts(vocab).items():
        look(rf"(?<![a-z]){re.escape(start)}(?![a-z])", 5, "merchants", key)

    taken: list[tuple[int, int, str, str]] = []
    for negative, _, start, field_name, name in sorted(found):
        end = start - negative
        if all(end <= other[0] or start >= other[1] for other in taken):
            taken.append((start, end, field_name, name))
    return sorted(taken)


def plain(text: str) -> str:
    """Lower case, with a phone keyboard's curly apostrophe made straight."""
    return text.lower().replace("\u2019", "'")


def _placeholder(index: int) -> str:
    # Letters only, so the patterns above see one plain word.
    return "qxz" + "".join(chr(ord("a") + int(digit)) for digit in str(index)) + "qxz"


_ARTICLE = r"(?:(?:my|the|our|any|a|an)\s+)*"
_AND_NAME = rf"\s*(?:\band\b|\bor\b|&)\s*{_ARTICLE}{PLACEHOLDER}"
MORE_AND = re.compile(rf"(?:{_AND_NAME})+")
MORE_COMMA = re.compile(rf"(?:\s*,\s*(?:(?:and|or)\s+)?{_ARTICLE}{PLACEHOLDER}|{_AND_NAME})+")
ASKED = re.compile(r"\b(?:how|what|what's|which|show|total)\b")
PERIOD_TO_END = re.compile(
    r"\s*(?:(?:in|for|during|this|last|since|from|between|over|so far)\b[^,]*)?[?.!\s]*$"
)


def _left_out(text: str) -> tuple[str, bool]:
    """The parts of the question that say what to leave out, whole lists included, and whether it
    is unclear where such a list ends."""
    parts = [m.group(1) or m.group(2) for m in EXCLUDE_AFTER.finditer(text)]
    parts += [m.group(1) or m.group(2) for m in LEFT_OUT_AFTER.finditer(text)]
    unclear = False
    for m in EXCLUDE.finditer(text):
        parts.append(m.group(1))
        # EXCLUDE stops at "and" and at a comma. "Excluding rent and gas" always goes on.
        if more := MORE_AND.match(text, m.end()):
            parts.append(more.group(0))
        # A comma may end the list or go on with it: "excluding rent, gas in May". It goes on when
        # nothing else is being asked about after it, or when the question itself comes next.
        more = MORE_COMMA.match(text, m.end())
        if more is None or "," not in more.group(0):
            continue
        before, after = text[: m.start()], text[more.end() :]
        asked_before = ASKED.search(before) and PERIOD_TO_END.match(after)
        if asked_before or re.match(rf"\s*,\s*{ASKED.pattern}", after):
            parts.append(more.group(0))
        else:
            unclear = True
    return " ".join(parts), unclear


def _unknown_in_lists(text: str) -> list[str]:
    """Words listed with a name that are no known name. Answering for the rest of the list would
    be a wrong total that looks right."""
    text = re.sub(r"[\"“”()]", " ", text)
    first = re.search(PLACEHOLDER, text)
    found: list[str] = []
    for pattern in (ITEM_AFTER_NAME, ITEM_AFTER_JOIN, ITEM_BEFORE_NAME):
        for m in pattern.finditer(text):
            if pattern is ITEM_AFTER_JOIN and first and m.start() < first.start():
                continue  # "my wife and kids spent on groceries": no list of names has begun
            item = m.group(1).strip()
            if re.search(PLACEHOLDER, item):
                continue
            if pattern is not ITEM_BEFORE_NAME and OPENER.match(item):
                continue
            unknown = " ".join(
                w for w in item.split() if w not in NOT_A_NAME and not PLAIN_NUMBER.fullmatch(w)
            )
            if unknown and unknown not in found:
                found.append(unknown)
    return found


@dataclass(frozen=True)
class Named:
    """A question with the names in it found."""

    text: str  # every name hidden behind a placeholder
    names: Mapping[str, tuple[str, str]]  # placeholder -> (field, name), but for what is left out

    def within(self, text: str) -> dict[str, tuple[str, ...]]:
        """The names in one part of the question, by field."""
        found: dict[str, list[str]] = {}
        for m in re.finditer(PLACEHOLDER, text):
            if m.group(0) in self.names:
                field_name, name = self.names[m.group(0)]
                if name not in found.setdefault(field_name, []):
                    found[field_name].append(name)
        return {field_name: tuple(sorted(names)) for field_name, names in found.items()}


def _read_names(q: str, vocab: Vocabulary, reading: FinanceReading) -> tuple[str, Named]:
    """Fill in the names. Returns the question with each category of several words hidden, so no
    later step reads part of it as something else: "Tax refund" is not a question about refunds.
    A category of one word stays, because "net income" and "this summer" mean what they say. So
    does a store's name, because banks write "TRANSFER TO SAVINGS" as one."""
    names: list[tuple[str, str]] = []

    def placeholder(field_name: str, name: str) -> str:
        names.append((field_name, name))
        return _placeholder(len(names) - 1)

    text, rest, at = "", "", 0
    for start, end, field_name, name in _spans(vocab, q):
        hidden = placeholder(field_name, name)
        text += q[at:start] + hidden
        several_words = re.search(r"\w\W+\w", q[start:end])
        hide = field_name == "categories" and several_words
        rest += q[at:start] + (hidden if hide else q[start:end])
        at = end
    text, rest = text + q[at:], rest + q[at:]

    mains = {key: _main_word(key) for key in vocab.merchants}
    main_counts = Counter(word for word in mains.values() if word)
    for key in vocab.merchants:
        short = [name for name in (key, *MERCHANT_WORDS.get(key, ())) if " " not in name]
        main = mains[key]
        # A short name stands for a merchant only if no other merchant shares it.
        if main and main_counts[main] == 1:
            short.append(main)
        for name in short:
            if _has(name, text):
                pattern = rf"(?<![a-z]){re.escape(name)}(?![a-z])"
                text = re.sub(pattern, placeholder("merchants", key), text)

    left_out, unclear = _left_out(text)
    excluded = {
        pair
        for index, pair in enumerate(names)
        if pair[0] != "accounts" and _placeholder(index) in left_out
    }

    def chosen(field_name: str, order: Iterable[str], *, out: bool) -> list[str]:
        return [
            name
            for name in order
            if (field_name, name) in names and ((field_name, name) in excluded) == out
        ]

    reading.accounts = chosen("accounts", vocab.accounts, out=False)
    reading.categories = chosen("categories", vocab.categories, out=False)
    reading.excluded_categories = chosen("categories", vocab.categories, out=True)
    reading.merchants = chosen("merchants", vocab.merchants, out=False)
    reading.excluded_merchants = chosen("merchants", vocab.merchants, out=True)

    by_placeholder = {_placeholder(index): pair for index, pair in enumerate(names)}
    for m in SIDE_BY_SIDE.finditer(text):
        first, second = by_placeholder[m.group(1)], by_placeholder[m.group(2)]
        if first != second and first[0] == second[0] == "categories":
            reading.problems.append(
                ("categories", f"could not tell if you mean {first[1]}, {second[1]} or both")
            )
    if unclear:
        reading.problems.append(("", "could not tell where the list of what to leave out ends"))
    # "Not a transfer" leaves something out in words EXCLUDE doesn't know.
    if NOT_THIS.search(EXCLUDE.sub(" ", text)):
        reading.problems.append(("", "could not tell which name the word 'not' leaves out"))
    if names:
        reading.problems += [("", f"'{word}' {LISTED}") for word in _unknown_in_lists(text)]
    kept = {word: pair for word, pair in by_placeholder.items() if pair not in excluded}
    return rest, Named(text, kept)


def _main_word(key: str) -> str | None:
    """A merchant's short name: its first word of 4+ letters that is not a common word."""
    return next(
        (
            w
            for w in re.findall(r"[a-z0-9']+", key)
            if w not in STOPWORDS and w not in COMMON_WORDS and len(w) >= 4 and w.isalpha()
        ),
        None,
    )


def _read_status(q: str) -> str | None:
    # "counting the one that's still pending" means both, so this comes first.
    if re.search(
        r"\b(includ\w*|count\w*|with)\b[a-z ']{0,25}\bpending\b|\bpending\b[a-z ']{0,15}"
        r"\b(too|as well|included|also)\b",
        q,
    ):
        return None
    if re.search(
        r"\bstill pending\b|\bonly pending\b|\bpending only\b|\bare pending\b|"
        r"\b(?:my|the|all) pending\b",
        q,
    ):
        return "pending"
    if re.search(
        r"\b(posted only|only posted|only (?:the )?(?:posted|cleared)|cleared only|not pending|"
        r"excluding pending|leave out pending|leaving out (?:anything )?pending|"
        r"ignore pending|ignoring pending|without (?:the )?pending|already posted|have posted|"
        r"has posted|that posted|posted (?:charges |transactions |ones |stuff )?only|"
        r"only (?:count )?(?:the )?posted|(?:that's|thats|that is|is) posted)\b",
        q,
    ):
        return "posted"
    return None


_NUMBER = r"(\d[\d,]*(?:\.\d\d)?)"
_NOT_MONEY = r"(?!\s*(?:times|months?|weeks?|days?|years?|purchases|percent\b|%))"
BETWEEN_AMOUNTS = re.compile(
    rf"\b(?:between|from)\s*\$\s*{_NUMBER}\s*(?:and|to|-)\s*\$?\s*{_NUMBER}"
    rf"|\$\s*{_NUMBER}\s*(?:to|-)\s*\$\s*{_NUMBER}"
    rf"|\bbetween\s+{_NUMBER}\s*(?:and|to|-)\s*{_NUMBER}\s*(?:dollars|bucks)\b"
)
# (the words, which field, what to add to the amount). Money has whole cents, so "at least $50" is
# over $49.99.
AMOUNTS: tuple[tuple[re.Pattern[str], str, Decimal], ...] = (
    (
        re.compile(rf"\$\s*{_NUMBER} (?:or|and) (?:more|up|over|above|higher)\b(?!\s*\$)"),
        "min_amount",
        Decimal("-0.01"),
    ),
    (
        re.compile(rf"\$\s*{_NUMBER} (?:or|and) (?:less|under|below|lower)\b(?!\s*\$)"),
        "max_amount",
        Decimal("0.01"),
    ),
    (re.compile(rf"\bat least\s*\$\s*{_NUMBER}"), "min_amount", Decimal("-0.01")),
    (re.compile(rf"\b(?:at most|up to)\s*\$\s*{_NUMBER}"), "max_amount", Decimal("0.01")),
    (
        re.compile(
            rf"\b(?:over|more than|above|(?:bigger|larger|greater|higher) than)\s*"
            rf"(?:\$\s*|(?<=\s)){_NUMBER}\b{_NOT_MONEY}(?:\s*(?:dollars|bucks)\b)?"
        ),
        "min_amount",
        Decimal(0),
    ),
    (
        re.compile(
            rf"\b(?:under|below|(?:less|smaller|lower|cheaper) than)\s*"
            rf"(?:\$\s*|(?<=\s)){_NUMBER}\b{_NOT_MONEY}(?:\s*(?:dollars|bucks)\b)?"
        ),
        "max_amount",
        Decimal(0),
    ),
)


def _read_amounts(q: str, reading: FinanceReading, sources: dict[str, Source]) -> str:
    """Fill in the amounts, and return the question without them: 'more than $100' is not a
    comparison of two things."""

    def money(text: str) -> Decimal:
        return Decimal(text.replace(",", ""))

    if re.search(r"\$\s*[\d,.]+ or (?:over|under|above|below|more than|less than)\s*\$", q):
        reading.problems.append(("", "could not read one amount or another"))
    if re.match(r"(?:so )?(?:did|do|does|have|has|had|is|are|was|were)\b", q) and "$" in q:
        reading.problems.append(("", "a yes or no about an amount can't be read yet"))
    if m := BETWEEN_AMOUNTS.search(q):
        low, high = (money(text) for text in m.groups() if text)
        reading.min_amount, reading.max_amount = low - CENT, high + CENT
        sources["min_amount"] = sources["max_amount"] = "question"
        return q[: m.start()] + " " + q[m.end() :]
    for pattern, name, more in AMOUNTS:
        if getattr(reading, name) is None and (m := pattern.search(q)):
            setattr(reading, name, max(money(m.group(1)) + more, Decimal(0)))
            sources[name] = "question"
            q = q[: m.start()] + " " + q[m.end() :]
    return q


REFUND_WORDS = re.compile(
    r"\b(refunds?|refunded|(?:got|gotten|get|given|gave|giving|came|come|coming) back|money back"
    r"|returns?)\b"
)
# Refunds named only to say they are taken off spending: the measure stays spending.
NET_OF_REFUNDS = re.compile(
    r"\b(net|after|once|taken off|take|minus|not counting|leave out|leaving out|excluding|"
    r"without|less|ignoring)\b[a-z ,']{0,30}\brefunds?\b|\brefunds?\b[a-z ,']{0,25}"
    r"\b(came|come|taken off|off|out|are not|aren't|excluded)\b"
)
INCOME_WORDS = re.compile(
    r"\b(income|earn|earned|earnings|paycheques?|paychecks?|salary|got paid|paid me)\b"
)
# Words that mean the reading can't express the question. Cleared only by a correction: then the
# person has seen the reading and said it is what they meant.
BLOCKERS = re.compile(
    r"\b(next (?:month|year|week|quarter)|should|when (?:did|was|were|do|is)|"
    r"which items|what items|"
    r"transfers?|transferred|move|moved|difference|day of the week|weekday|weekdays|"
    r"no category|uncategori[sz]ed|percent|percentage|net savings|net income|saved|"
    r"compared?|vs|versus|or more|each time|every time|most often|weekends?|left my|came in|"
    r"went out|how many months|which months|what months|months did|day of week|"
    r"don't have a category|without a category|have no category)\b"
)
ONLY_ASKING = frozenset(
    """
    a all amount cost did do for have how i i've in is money much my of on our overall please show
    so spend spending spent tell that the total us me was we we've were what what's whats
    """.split()  # noqa: SIM905
)
# Those of them that a difference, a share or what was left over explains.
SHAPE_WORDS = re.compile(
    r"\b(difference|percent|percentage|net savings|net income|saved|compared?|vs|versus)\b"
)
ALL_SPENDING = re.compile(
    r"\b(total spending|all (?:my )?spending|my spending|spending in total|everything|overall|"
    r"spend in total|spent in total|total spend|in total|all purchases|purchases|altogether|"
    r"everything|all of it|all in|transactions|charges|single purchase)\b"
)

# Any amount after "than" was read before this.
TWO_THINGS = re.compile(r"(?<!other )(?<!rather )(?<!less )(?<!more )\bthan\b")
# Words that settle the kind of answer. Checked in order; first match wins. From the spike.
KIND_RULES: list[tuple[str, str]] = [
    (
        r"\bhow much (?:more|less)\b|\b(?:more|less)\b.*\bthan\b|\b(more|less) (?:at|on)\b|"
        r"\bor at\b|\bdifference\b|\bcompared?\b|\bvs\b|\bor\b[a-z ']{1,30}\b(?:cost|spend|spent)\b"
        r"[a-z ']{0,10}\bmore\b",
        "compare",
    ),
    (
        r"\b(?:top|biggest|largest|highest) (\d+|two|three|four|five|ten)\b"
        r"|\b(\d+|two|three|four|five|ten) "
        r"(?:biggest|largest|top|most|highest)\b|\bwhich (\d+|two|three|four|five|ten) "
        r"(?:merchants|places|stores|shops|categories)\b",
        "top_n",
    ),
    (r"\bhow many\b|\bhow often\b|\bnumber of\b|\bcount of\b", "count"),
    (
        r"\b(average|typical|on average|per month|a month|each month on average)\b.*\b(month)\b|"
        r"\b(?:a|per|each) month\b.*\baverage\b|\baverage per month\b|\btypical month\b|"
        r"\bmonthly average\b|\baverage monthly\b",
        "average_period",
    ),
    (r"\baverage\b|\bavg\b|\btypical\b|\busual\b", "average_item"),
    (
        r"\b(?:for )?each (?:month|quarter)\b|\bby (?:month|quarter)\b|\bmonth by month\b|"
        r"\bper (?:month|quarter)\b|\bmonthly totals\b",
        "per_period",
    ),
    (
        r"\b(?:for )?each (?:category|merchant|store)\b|\bby (?:category|merchant|store)\b|"
        r"\bper (?:category|merchant|store)\b|\bbreak(?:down| down)\b",
        "per_group",
    ),
    (
        r"\bwhich month\b|\bwhat month\b|\bhighest month(?:ly)?\b|\bbiggest month\b|"
        r"\bwhich quarter\b|\bworst month\b",
        "largest_period",
    ),
    (
        r"\bwhich (?:category|merchant|store|place)\b|\bwhere did i spend the most\b"
        r"|\bwhat (?:category|merchant|store|place)\b.*\b(?:most|biggest|largest|highest)\b"
        r"|\b(?:biggest|largest|top|highest)(?: spending| expense)? "
        r"(?:category|merchant|store|shop)\b",
        "largest_group",
    ),
    (r"\b(smallest|cheapest|lowest)\b", "smallest_item"),
    (r"\b(largest|biggest|highest|most expensive|priciest)\b(?! month)", "largest_item"),
    (r"\bhow much\b|\bwhat did i spend\b|\btotal\b|\bcost me\b|\bspent?\b", "total"),
]


def kind_from_words(q: str) -> str | None:
    if TWO_THINGS.search(q):
        return "compare"
    for pattern, kind in KIND_RULES:
        if re.search(pattern, q):
            return kind
    return None


def _top_n(q: str) -> int | None:
    m = (
        re.search(r"\b(?:top|biggest|largest|highest) (\d+|two|three|four|five|ten)\b", q)
        or re.search(r"\b(\d+|two|three|four|five|ten) (?:biggest|largest|top|most|highest)\b", q)
        or re.search(
            r"\bwhich (\d+|two|three|four|five|ten) (?:merchants|places|stores|shops|categ)", q
        )
    )
    if not m:
        return None
    return int(m.group(1)) if m.group(1).isdigit() else NUMBERS[m.group(1)]


def _group_by(q: str, kind: str) -> str | None:
    if kind in BY_PERIOD:
        return "quarter" if re.search(r"\bquarters?\b", q) else "month"
    if kind in GROUPED:
        if re.search(r"\bcategor", q):
            return "category"
        if re.search(r"\b(merchant|merchants|store|stores|place|places|shop|shops|where)\b", q):
            return "merchant"
    return None


def _read_shape(
    rest: str,
    named: Named,
    reading: FinanceReading,
    sources: dict[str, Source],
    today: date,
) -> str | None:
    """A difference, a share, or what was left over: the questions that need two totals. None if
    the question is none of these. One that can't be read is a problem, and never one total."""
    try:
        if re.search(r"\b(?:not|never|no)\b|n't\b", EXCLUDE.sub(" ", named.text)):
            if is_left_over(rest) or SHARE.search(rest) or is_difference(named.text):
                raise NotRead("could not tell what 'not' leaves out")
            return None
        if is_left_over(rest):
            _only_a_period(reading)
            read_left_over(named, today, read_period, NOT_A_NAME)
            reading.measure, reading.categories = "spend", []
            kind = "left_over"
        elif SHARE.search(rest):
            period = Period(tuple(reading.months or ()) or None, reading.days, reading.period_text)
            narrowed = reading.min_amount is not None or reading.max_amount is not None
            reading.share_of = read_share(named, period, NOT_A_NAME, narrowed)
            if reading.measure == "refunds":
                raise NotRead("a percentage of refunds can't be read yet")
            reading.measure = "spend"
            reading.categories = [name for name in reading.categories if name != "Income"]
            kind = "share"
            sources["share_of"] = "question"
        elif kind_from_words(rest) == "compare" or is_difference(named.text):
            if reading.min_amount is not None or reading.max_amount is not None:
                raise NotRead("a comparison can't have an amount in it yet")
            one, two = read_difference(named, today, read_period, NOT_A_NAME)
            _take(reading, one)
            reading.against = _against(one, two)
            reading.problems = [p for p in reading.problems if p[0] != "months"]
            for name in ("months", "days"):
                sources.pop(name, None)
                if getattr(reading, name) is not None:
                    sources[name] = "question"
            kind = "difference"
            sources["against"] = "question"
        else:
            return None
    except NotRead as error:
        reading.problems.append(("", str(error)))
        sources["kind"] = "default"
        return "total"
    # Every word has been looked at, with fewer allowed than in a list of names.
    reading.problems = [p for p in reading.problems if not p[1].endswith(LISTED)]
    sources["measure"] = "question"
    return kind


def _only_a_period(reading: FinanceReading) -> None:
    named = [*reading.merchants, *reading.accounts, *reading.excluded_merchants]
    named += [c for c in (*reading.categories, *reading.excluded_categories) if c != "Income"]
    if named or reading.status or reading.min_amount or reading.max_amount:
        raise NotRead("what was left over is of all income and spending, and not of a part")


def _take(reading: FinanceReading, side: Side) -> None:
    for name in ("categories", "merchants", "accounts"):
        setattr(reading, name, list(side.names.get(name, ())))
    reading.months = list(side.period.months) if side.period.months else None
    reading.days, reading.period_text = side.period.days, side.period.words


def _against(one: Side, two: Side) -> Against:
    if not one.period.same(two.period):
        return Against(months=two.period.months, days=two.period.days)

    def names(name: str) -> tuple[str, ...] | None:
        there = two.names.get(name, ())
        return None if one.names.get(name, ()) == there else there

    return Against(names("categories"), names("merchants"), names("accounts"))


def other_side(reading: FinanceReading) -> FinanceReading:
    """What a difference takes away, as a reading of its own."""
    against = reading.against
    assert against is not None
    out = replace(reading, against=None, kind="total")
    for name in ("categories", "merchants", "accounts"):
        if (names := getattr(against, name)) is not None:
            setattr(out, name, list(names))
    if against.months is not None or against.days is not None:
        out.months = list(against.months) if against.months else None
        out.days, out.period_text = against.days, ""
    return out


def larger_total(reading: FinanceReading) -> FinanceReading:
    """What a share is a share of, as a reading of its own."""
    out = replace(reading, kind="total", share_of=None, min_amount=None, max_amount=None)
    for name in ("categories", "merchants", "accounts"):
        if name != reading.share_of:
            setattr(out, name, [])
    if reading.share_of == "income":
        out.measure, out.excluded_categories, out.excluded_merchants = "income", [], []
    return out


def _two_totals(reading: FinanceReading) -> tuple[FinanceReading, FinanceReading]:
    one = replace(reading, kind="total", against=None, share_of=None)
    if reading.kind == "difference":
        return one, other_side(reading)
    if reading.kind == "share":
        return one, larger_total(reading)
    earned = replace(one, measure="income", excluded_categories=[], excluded_merchants=[])
    return earned, one


def _asks_for_all(rest: str, period_text: str) -> bool:
    """Whether nothing but a period is said about the spending: "how much did I spend last week?"
    Any other word may be a name that the reader missed."""
    if not period_text:
        return False
    words = re.findall(r"[^\W_]+(?:'[^\W_]+)*", rest.replace(period_text, " "))
    return SPENT.search(rest) is not None and set(words) <= ONLY_ASKING


def _all_names(text: str, vocab: Vocabulary) -> list[tuple[int, int]]:
    """Where a text has the name of a store, a category or an account, or the word for a store."""
    mains = {main for key in vocab.merchants if (main := _main_word(key))}
    words = [m.span() for m in re.finditer(r"[a-z0-9']+", text) if m.group() in mains]
    return [*(span[:2] for span in _spans(vocab, text)), *words]


def _also_means(name: str, vocab: Vocabulary) -> Means:
    """What a trip's name may mean when a question gives the name alone."""
    words = set(re.findall(r"[^\W_]+", name))
    ordinary = {*MONTHS, *NOT_A_NAME, *STOPWORDS, *"spring summer fall autumn winter".split()}  # noqa: SIM905
    if all(word in ordinary or word.isdigit() for word in words):
        return "name"
    if any(span[:2] == (0, len(name)) for span in _spans(vocab, name)) or name in vocab.merchants:
        return "name"
    if _spans(vocab, name) or words & {_main_word(key) for key in vocab.merchants}:
        return "part"
    return None


def read_question(question: str, vocab: Vocabulary, today: date) -> FinanceReading:
    """The reading of the question alone, before any correction."""
    q = plain(question).replace("qxz", " ")  # never mistake typed text for a placeholder
    reading = FinanceReading()
    sources: dict[str, Source] = {}

    q = _read_amounts(q, reading, sources)
    in_trips = read_trips(
        q,
        vocab.trips,
        lambda name: _also_means(name, vocab),
        lambda text: _all_names(text, vocab),
    )
    q, reading.trips = in_trips.rest, list(in_trips.names)
    if in_trips.names:
        sources["trips"] = "question"
    if in_trips.problem:
        reading.problems.append(("", in_trips.problem))
    rest, named = _read_names(q, vocab, reading)
    months, period_text, unread = read_period(rest, today)
    try:
        if found := read_days(rest, today):
            reading.days, period_text = found
            months, unread = None, None
            sources["days"] = "question"
    except NoSuchDay as error:
        months, period_text, unread = None, "", f"could not read the days in '{error}'"
    if months == []:
        months, unread = None, "could not read the period"
    reading.months, reading.period_text = months, period_text
    if unread:
        reading.problems.append(("months", unread))
    if months is not None:
        sources["months"] = "question"
    reading.status = _read_status(rest)
    if reading.status:
        sources["status"] = "question"

    if REFUND_WORDS.search(rest) and not NET_OF_REFUNDS.search(rest):
        reading.measure = "refunds"
        sources["measure"] = "question"
    elif INCOME_WORDS.search(rest) or "Income" in reading.categories:
        reading.measure = "income"
        sources["measure"] = "question"
        reading.categories = [c for c in reading.categories if c != "Income"]

    kind = _read_shape(rest, named, reading, sources, today) or kind_from_words(rest)
    if kind == "compare":
        reading.problems.append(("", CANT))
        kind = "total"
        sources["kind"] = "default"
    elif kind is None:
        kind = "total"
        sources["kind"] = "default"
    else:
        sources["kind"] = "question"
    reading.kind = kind

    if kind == "top_n":
        reading.n = _top_n(rest)
        if reading.n is not None:
            sources["n"] = "question"
    reading.group_by = _group_by(rest, kind)
    if reading.group_by is not None:
        sources["group_by"] = "question" if kind in GROUPED else "default"

    for name in ("categories", "merchants", "accounts", "excluded_categories"):
        if getattr(reading, name):
            sources[name] = "question"
    if reading.excluded_merchants:
        sources["excluded_merchants"] = "question"

    if reading.measure == "income" and kind not in SHAPES and SPENT.search(rest):
        reading.problems.append(("measure", "could not tell if you mean income or spending"))
    # Words inside "not counting transfers" leave something out; they don't block the reading.
    other_words = EXCLUDE.sub(" ", rest)
    if reading.days is not None:
        other_words = other_words.replace(reading.period_text, " ")  # "last weekend" was read
    if kind in SHAPES:
        other_words = SHAPE_WORDS.sub(" ", other_words)
    if m := BLOCKERS.search(other_words):
        reading.problems.append(("", f"the reading can't express '{m.group(0)}'"))
    # Guards against a name the reader missed turning into a total of everything. A question
    # that leaves something out, or names a status or an amount, is about everything else.
    has_target = (
        reading.categories
        or reading.merchants
        or reading.accounts
        or reading.trips
        or reading.excluded_categories
        or reading.excluded_merchants
        or reading.status
        or reading.min_amount is not None
        or reading.max_amount is not None
    )
    if (
        not has_target
        and kind not in GROUPED | SHAPES
        and reading.measure == "spend"
        and not ALL_SPENDING.search(q)
        and not (kind == "total" and _asks_for_all(rest, reading.period_text))
    ):
        reading.problems.append(
            (
                "",
                "found no category, merchant or account, and the question is not about all"
                " spending",
            )
        )
    reading.sources = sources
    return reading


# ---- corrections -------------------------------------------------------------------------------


def _list(value: str, empty: str) -> list[str]:
    if value.strip().lower() in (empty, ""):
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def _canonical(value: str, choices: tuple[str, ...], what: str) -> str:
    for choice in choices:
        if choice.lower() == value.lower():
            return choice
    listed = ", ".join(choices[:40]) + (" ..." if len(choices) > 40 else "")
    raise CorrectionError(f"no {what} named '{value}'; known: {listed}")


def _month(value: str) -> str:
    m = re.fullmatch(r"(20\d\d)-(\d\d)", value.strip())
    if not m or not 1 <= int(m.group(2)) <= 12:
        raise CorrectionError(f"'{value}' is not a month like 2026-07")
    return value.strip()


def parse_months(value: str) -> list[str] | None:
    text = value.strip().lower()
    if text in ("all", ""):
        return None
    if ".." in text:
        start, _, end = text.partition("..")
        first, last = _month(start), _month(end)
        if first > last:
            raise CorrectionError(f"'{value}' ends before it starts")
        months = _months_between((int(first[:4]), int(first[5:])), (int(last[:4]), int(last[5:])))
        if len(months) > 240:
            raise CorrectionError("more than 20 years of months")
        return months
    months = sorted({_month(part) for part in text.split(",") if part.strip()})
    if not months:
        raise CorrectionError(f"'{value}' names no month; use 'all' for all dates")
    return months


def _choice(value: str, allowed: tuple[str, ...], name: str) -> str:
    text = value.strip().lower()
    if text not in allowed:
        raise CorrectionError(f"{name} must be one of: {', '.join(allowed)}")
    return text


def apply_corrections(
    reading: FinanceReading, corrections: Mapping[str, str], vocab: Vocabulary
) -> FinanceReading:
    """A new reading with each corrected field replaced. Every value is checked against the
    vocabulary or a fixed list, so the SQL can only ever contain known names."""
    out = replace(reading, sources=dict(reading.sources), problems=list(reading.problems))
    for name, value in corrections.items():
        if name == "kind":
            out.kind = _choice(value, get_args(Kind), name)
        elif name == "measure":
            out.measure = _choice(value, get_args(Measure), name)
        elif name == "status":
            status = _choice(value, ("posted", "pending", "any"), name)
            out.status = None if status == "any" else status
        elif name == "group_by":
            out.group_by = _choice(value, get_args(GroupBy), name)
        elif name in ("categories", "excluded_categories"):
            names = _list(value, "any" if name == "categories" else "none")
            setattr(out, name, [_canonical(v, vocab.categories, "category") for v in names])
        elif name in ("merchants", "excluded_merchants"):
            names = _list(value, "any" if name == "merchants" else "none")
            keys = tuple(vocab.merchants)
            setattr(out, name, [_canonical(v, keys, "merchant") for v in names])
        elif name == "accounts":
            out.accounts = [_canonical(v, vocab.accounts, "account") for v in _list(value, "any")]
        elif name == "trips":
            out.trips = [_canonical(v, vocab.trips, "trip") for v in _list(value, "any")]
        elif name == "months":
            out.months, out.days = parse_months(value), None
            out.period_text = ""
            out.sources.pop("days", None)
        elif name == "days":
            out.days, out.months = _days(value), None
            out.period_text = ""
            out.sources.pop("months", None)
        elif name in ("min_amount", "max_amount"):
            setattr(out, name, _amount(value))
        elif name == "against":
            pass  # it depends on the names, so it comes last
        elif name == "share_of":
            out.share_of = _choice(value, get_args(Whole), name)
        elif name == "n":
            out.n = _count(value)
        else:
            raise CorrectionError(f"no field '{name}'")
        out.sources[name] = "correction"
    if "against" in corrections:
        out.against = _parse_against(corrections["against"], out, vocab)
    _drop_unused(out, corrections)
    # A corrected field clears the problems tied to it. Any correction at all clears the ones
    # tied to no field: the person has seen the whole reading and said it is what they meant.
    cleared = {*corrections, *(("months",) if "days" in corrections else ())}
    out.problems = [(f, why) for f, why in out.problems if f not in cleared]
    if corrections:
        out.problems = [(f, why) for f, why in out.problems if f]
    return out


def _drop_unused(reading: FinanceReading, corrections: Mapping[str, str]) -> None:
    """n and group_by mean something only for some kinds. For any other kind they are cleared,
    so the screen never shows a field the SQL ignores; correcting one is refused."""
    uses_n = reading.kind == "top_n"
    uses_group = reading.kind in GROUPED or reading.kind in BY_PERIOD
    for name, used in (
        ("n", uses_n),
        ("group_by", uses_group),
        ("against", reading.kind == "difference"),
        ("share_of", reading.kind == "share"),
    ):
        if used:
            continue
        if name in corrections:
            raise CorrectionError(f"{name} is not used with kind={reading.kind}")
        setattr(reading, name, None)
        reading.sources.pop(name, None)
    if reading.kind == "share" and reading.share_of is None:
        reading.share_of = "spending"
    if "group_by" in corrections:
        return  # the person's value stands; build_sql declines one that doesn't fit the kind
    if reading.kind in BY_PERIOD and reading.group_by not in ("month", "quarter"):
        reading.group_by = "month"
        reading.sources["group_by"] = "default"
    if reading.kind in GROUPED and reading.group_by not in ("category", "merchant"):
        reading.group_by = None
        reading.sources.pop("group_by", None)


def _days(value: str) -> Days | None:
    try:
        return parse_days(value)
    except ValueError:
        raise CorrectionError(f"'{value}' is not days like 2026-10-03..2026-10-17") from None


def _parse_against(value: str, reading: FinanceReading, vocab: Vocabulary) -> Against | None:
    """Names, months or days, whichever the value is."""
    if value.strip().lower() in ("", "none"):
        return None
    if re.match(r"\s*20\d\d-\d\d-", value):
        return Against(days=_days(value))
    if re.match(r"\s*20\d\d-", value):
        months = parse_months(value)
        return Against(months=tuple(months or ()))
    names = _list(value, "none")
    if not names:
        raise CorrectionError(f"'{value}' names nothing to compare with")
    for name, choices in (
        ("categories", vocab.categories),
        ("merchants", tuple(vocab.merchants)),
        ("accounts", vocab.accounts),
    ):
        known = {choice.lower(): choice for choice in choices}
        if all(one.lower() in known for one in names):
            against = tuple(known[one.lower()] for one in names)
            # A category against a store: the other side has the one and not the other. A category
            # against a category, both at one store: the store counts for both.
            stores = () if reading.merchants and not reading.categories else None
            categories = () if reading.categories and not reading.merchants else None
            if name == "categories":
                return Against(categories=against, merchants=stores)
            if name == "merchants":
                return Against(categories=categories, merchants=against)
            return Against(accounts=against)
    raise CorrectionError(f"'{value}' is no list of categories, of merchants or of accounts")


def _amount(value: str) -> Decimal | None:
    text = value.strip().lstrip("$").replace(",", "")
    if text.lower() in ("none", ""):
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise CorrectionError(f"'{value}' is not an amount") from None
    if not amount.is_finite() or amount < 0 or amount > MAX_AMOUNT:
        raise CorrectionError(f"'{value}' is not an amount between 0 and {MAX_AMOUNT}")
    return amount.quantize(Decimal("0.01"))


def _count(value: str) -> int:
    if not re.fullmatch(r"\d{1,3}", value.strip()) or not 1 <= int(value) <= MAX_N:
        raise CorrectionError(f"n must be a whole number from 1 to {MAX_N}")
    return int(value)


# ---- SQL from the reading ----------------------------------------------------------------------


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _in(column: str, values: list[str]) -> str:
    return f"{column} IN ({', '.join(_quote(v) for v in values)})"


def _at(stores: list[str], vocab: Vocabulary) -> str:
    """Rows at these stores, by every way the bank writes them."""
    return _in(STORE_SQL, [name for store in stores for name in vocab.written(store)])


def with_stores(
    vocab: Vocabulary, longest: int | None = None, view: str = "ask.transactions"
) -> str:
    """The view, with the store that each name means where they differ. A list of values, because
    which names belong together is worked out from all of them, not from each one. If the list has
    more characters than `longest`, no name is joined, and the caller must be right without it."""
    pairs = [
        f"({_quote(name)}, {_quote(store)})"
        for store in vocab.merchants
        for name in vocab.written(store)
        if name != store
    ]
    if not pairs or (longest is not None and sum(map(len, pairs)) > longest):
        pairs = ["(NULL::text, NULL::text)"]
    return (
        f"{view} LEFT JOIN (VALUES {', '.join(pairs)}) AS s(written, store)"
        f" ON s.written = {STORE_SQL}"
    )


def build_sql(reading: FinanceReading, vocab: Vocabulary) -> tuple[str | None, list[str]]:
    """(SQL, []) or (None, reasons). Reads only the reading's fields; never the question."""
    missing = [why for _, why in reading.problems]
    kind, measure = reading.kind, reading.measure
    if kind == "top_n" and reading.n is None:
        missing.append("could not read how many to list (n)")
    if kind in GROUPED and reading.group_by not in ("category", "merchant"):
        missing.append("could not tell whether to group by category or merchant (group_by)")
    if kind in BY_PERIOD and reading.group_by not in ("month", "quarter"):
        missing.append("group_by must be month or quarter for this kind")
    if kind == "average_period" and not reading.months:
        missing.append("an average per month needs the months")
    if kind == "difference" and reading.against is None:
        missing.append("could not tell what to compare with (against)")
    if kind == "left_over" and (named_parts := _parts_of_all(reading)):
        missing.append(f"what was left over is of everything; clear {', '.join(named_parts)}")
    if kind in ("share", "left_over") and measure != "spend":
        missing.append(f"{kind} is worked out from spending; set measure to spend")
    whole = reading.share_of if kind == "share" else None
    if whole not in (None, "spending", "income") and not getattr(reading, whole):
        missing.append(f"a share of {whole} needs their names")
    if kind == "share" and reading.share_of != "categories":
        out = [name for name in reading.categories if name in (vocab.left_out or ())]
        if out:
            missing.append(f"{', '.join(out)} is left out of totals, so it is no part of one")
    if reading.trips and (kind in SHAPES or measure == "income"):
        missing.append("a trip can't be in a comparison, a share or income yet; clear trips")
    if measure == "income" and reading.categories:
        missing.append("income has no spending category; clear categories")
    if measure == "income" and "Income" in reading.excluded_categories:
        missing.append("income can't leave out the Income category")
    if measure != "income" and (vocab.left_out is None or vocab.set_aside is None):
        missing.append(
            "could not read what is left out of totals; is the database up, and has"
            " `redoubt db setup` been run since the last update?"
        )
    if missing:
        return None, missing
    if kind in SHAPES:
        return _two_totals_sql(reading, vocab), []
    value, rows, items = _counted(reading, vocab)

    source = "ask.transactions"
    if kind in GROUPED and reading.group_by == "merchant":
        source = with_stores(vocab)

    def query(select: str, conditions: list[str], tail: str = "") -> str:
        clause = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        return f"SELECT {select} FROM {source}{clause}{tail}"

    if kind == "total":
        return query(f"SUM({value}) AS total", rows), []
    # A split purchase is several rows with one id (ADR 0060), and still one purchase.
    if kind == "count":
        return query("COUNT(DISTINCT id) AS n", items), []
    if kind == "average_item":
        return query(f"ROUND(SUM({value}) / COUNT(DISTINCT id), 2) AS average", items), []
    if kind == "average_period":
        assert reading.months
        return query(f"ROUND(SUM({value}) / {len(reading.months)}, 2) AS average", rows), []
    if kind in ("largest_item", "smallest_item"):
        order = "DESC" if kind == "largest_item" else "ASC"
        tail = f" GROUP BY id, description ORDER BY amount {order} LIMIT 1"
        return query(f"description, SUM({value}) AS amount", items, tail), []
    if kind in BY_PERIOD:
        column = reading.group_by or "month"
        if kind == "per_period":
            tail = f" GROUP BY {column} ORDER BY {column}"
        else:
            tail = f" GROUP BY {column} ORDER BY total DESC LIMIT 1"
        return query(f"{column}, SUM({value}) AS total", rows, tail), []
    # A merchant is a store, so two branches of one chain are one merchant. Listing every category
    # keeps the rows with none as their own group, or the list would not add up. A ranking leaves
    # them out, because "no category" can't be the biggest category, and `show_fields` says so.
    if reading.group_by == "category":
        column, label = "category", "category"
    else:
        column, label = f"COALESCE(s.store, {STORE_SQL})", "merchant"
    if kind == "per_group":
        tail = f" GROUP BY 1 HAVING SUM({value}) <> 0 ORDER BY 1"
        return query(f"{column} AS {label}, SUM({value}) AS total", rows, tail), []
    limit = 1 if kind == "largest_group" else reading.n
    tail = f" GROUP BY 1 HAVING SUM({value}) <> 0 ORDER BY total DESC LIMIT {limit}"
    return query(f"{column} AS {label}, SUM({value}) AS total", rows, tail), []


def _parts_of_all(reading: FinanceReading) -> list[str]:
    names = (
        *("categories", "merchants", "accounts", "excluded_categories", "excluded_merchants"),
        *("status", "min_amount", "max_amount"),
    )
    return [name for name in names if getattr(reading, name)]


def _two_totals_sql(reading: FinanceReading, vocab: Vocabulary) -> str:
    def total(one: FinanceReading) -> str:
        value, rows, _ = _counted(one, vocab)
        where = f" WHERE {' AND '.join(rows)}" if rows else ""
        return f"(SELECT COALESCE(SUM({value}), 0) FROM ask.transactions{where})"

    first, second = (total(one) for one in _two_totals(reading))
    answer, one, two = {
        "difference": ("this - compared_with AS difference", "this", "compared_with"),
        "share": ("ROUND(100 * part / NULLIF(whole, 0), 1) AS percent", "part", "whole"),
        "left_over": ("income - spending AS left_over", "income", "spending"),
    }[reading.kind]
    return f"SELECT {answer}, {one}, {two} FROM (SELECT {first} AS {one}, {second} AS {two}) AS t"


def _counted(reading: FinanceReading, vocab: Vocabulary) -> tuple[str, list[str], list[str]]:
    """Which rows a reading covers. (the money each row counts for, the conditions for a total, the
    conditions for one purchase, refund or payment)"""
    kind, measure = reading.kind, reading.measure
    where: list[str] = []
    if reading.categories:
        where.append(_in("category", reading.categories))
    if reading.merchants:
        where.append(_at(reading.merchants, vocab))
    if reading.accounts:
        where.append(_in("account", reading.accounts))
    if reading.trips:
        where.append(_in("trip", reading.trips))
    if reading.months:
        where.append(_in("month", reading.months))
    if reading.days:
        where.append(f"posted_on BETWEEN '{reading.days.first}' AND '{reading.days.last}'")
    if reading.status:
        where.append(f"status = {_quote(reading.status)}")
    if reading.excluded_categories:
        where.append(f"(category IS NULL OR NOT {_in('category', reading.excluded_categories)})")
    if reading.excluded_merchants:
        where.append(f"NOT {_at(reading.excluded_merchants, vocab)}")

    # `spend` is 0 for a category left out of totals. Asked for by name, it still has an answer.
    # A total nets money in against money out. One item is counted by its size: a payment to a card
    # comes in as money received, and "my biggest card payment" still means the largest one.
    named = [name for name in reading.categories if name in (vocab.left_out or ())]
    spend = size = "spend"
    if named:
        its_own = f"(CASE WHEN {_in('category', named)} AND NOT is_transfer AND NOT left_out THEN"
        spend, size = f"{its_own} -amount ELSE spend END)", f"{its_own} abs(amount) ELSE spend END)"

    # rows: which rows a total covers. items: which rows count as one purchase, refund or payment
    # for counts, averages and largest/smallest.
    if measure == "spend":
        value = spend
        rows = list(where)
        items = [*where, f"{size} > 0"]
        if kind in ("average_item", "largest_item", "smallest_item"):
            value = size
    elif measure == "refunds":
        value = f"-{spend}"
        rows = [*where, f"{spend} < 0"]
        items = rows
    else:
        value = "amount"
        rows = [*where, "category = 'Income'"]
        items = rows
    if reading.min_amount is not None:
        # Of a split purchase, the amount asked about is the whole purchase's.
        one = f"COALESCE(part_of, {size})" if measure == "spend" else value
        over = f"{one} > {reading.min_amount}"
        rows, items = [*rows, over], [*items, over]
    if reading.max_amount is not None:
        one = f"COALESCE(part_of, {size})" if measure == "spend" else value
        # A refund is under any amount, and is not a purchase.
        under = [f"{one} < {reading.max_amount}", *([f"{size} > 0"] if measure == "spend" else [])]
        rows, items = [*rows, *under], [*items, *under[:1]]
    if kind in RANKED and reading.group_by == "category":
        rows = [*rows, "category IS NOT NULL"]
    return value, rows, items


def build_rows_sql(reading: FinanceReading, vocab: Vocabulary) -> str | None:
    """The rows behind the answer, newest first, each with the money it counts for. None if the
    reading has no answer. The same conditions as the answer, so the two can't disagree."""
    if build_sql(reading, vocab)[0] is None:
        return None
    if reading.kind in ("difference", "left_over"):
        return _rows_of_both(reading, vocab)
    value, rows, items = _counted(reading, vocab)
    one_by_one = ("count", "average_item", "largest_item", "smallest_item")
    conditions = items if reading.kind in one_by_one else [*rows, f"{value} <> 0"]
    return (
        f"SELECT posted_on, {SHOWN_NAME}, category, account, id, {value} AS amount"
        f" FROM ask.transactions WHERE {' AND '.join(conditions)}"
        " ORDER BY posted_on DESC, description, amount"
    )


def _rows_of_both(reading: FinanceReading, vocab: Vocabulary) -> str:
    sides: list[tuple[str, str]] = []
    for one in _two_totals(reading):
        value, rows, _ = _counted(one, vocab)
        sides.append((" AND ".join([*rows, f"{value} <> 0"]), value))
    (first, value), (second, other) = sides
    return (
        f"SELECT posted_on, {SHOWN_NAME}, category, account, id,"
        f" CASE WHEN {first} THEN {value} ELSE {other} END AS amount"
        f" FROM ask.transactions WHERE ({first}) OR ({second})"
        " ORDER BY posted_on DESC, description, amount"
    )


# ---- what the person sees ----------------------------------------------------------------------


def _names(values: list[str], empty: str) -> str:
    return ", ".join(values) if values else empty


def _store_names(stores: list[str], empty: str, vocab: Vocabulary) -> str:
    """Each store, how many of the bank's names it covers, and which like it are not counted."""
    parts: list[str] = []
    for store in stores:
        notes: list[str] = []
        if (ways := len(vocab.written(store))) > 1:
            notes.append(f"{ways} ways the bank writes it")
        if apart := [s for s in vocab.similar.get(store, ()) if s not in stores]:
            more = f" and {len(apart) - 5} more" if len(apart) > 5 else ""
            notes.append(f"not counted: {', '.join(apart[:5])}{more}")
        parts.append(f"{store} ({'; '.join(notes)})" if notes else store)
    return ", ".join(parts) or empty


def set_aside(reading: FinanceReading, vocab: Vocabulary) -> list[SetAside]:
    """The rows no total counts that this reading would have counted: the conditions of `_counted`,
    on the few rows there are. A deposit that waits for an answer may be income."""
    if reading.kind in SHAPES and (reading.kind != "difference" or reading.against):
        one, two = (set_aside(side, vocab) for side in _two_totals(reading))
        return [row for row in vocab.set_aside or () if row in one or row in two]
    stores = {written: store for store, group in vocab.merchants.items() for written in group}
    never = {"Income", *(vocab.left_out or ())} - set(reading.categories)

    def counts(row: SetAside) -> bool:
        store = stores.get(row.description, "")
        return (
            (row.waiting or reading.measure != "income")
            and row.category not in never
            and (not reading.categories or row.category in reading.categories)
            and (not reading.merchants or store in reading.merchants)
            and (not reading.accounts or row.account in reading.accounts)
            and (not reading.trips or row.trip in reading.trips)
            and (not reading.months or f"{row.day:%Y-%m}" in reading.months)
            and (not reading.days or reading.days.first <= row.day <= reading.days.last)
            and (not reading.status or row.status == reading.status)
            and row.category not in reading.excluded_categories
            and store not in reading.excluded_merchants
            and (reading.measure == "spend" or row.amount > 0)
            and (reading.min_amount is None or abs(row.amount) > reading.min_amount)
            and (reading.max_amount is None or abs(row.amount) < reading.max_amount)
        )

    return [row for row in vocab.set_aside or () if counts(row)]


def set_aside_text(rows: Sequence[SetAside]) -> str:
    """Such as `2 purchases you left out, $1,200.00 in all`. Empty if there are none."""
    out = [row.amount for row in rows if not row.waiting]
    waiting = [row.amount for row in rows if row.waiting]
    said = [
        f"{len(amounts)} {word}{'' if len(amounts) == 1 else 's'} {why},"
        f" ${abs(sum(amounts, Decimal(0))):,.2f} in all"
        for amounts, word, why in (
            (out, "purchase", "you left out"),
            (waiting, "deposit", "you haven't named yet"),
        )
        if amounts
    ]
    return " and ".join(said)


def _measure_text(reading: FinanceReading, vocab: Vocabulary) -> str:
    """The measure, and what is left out of totals that this answer leaves out or counts."""
    text = _with_categories(reading, vocab)
    aside = set_aside_text(set_aside(reading, vocab))
    return f"{text}; not counted: {aside}" if aside else text


def _with_categories(reading: FinanceReading, vocab: Vocabulary) -> str:
    text = MEASURE_HELP.get(reading.measure, reading.measure)
    if reading.kind == "left_over":
        text = f"{MEASURE_HELP['income']} minus {MEASURE_HELP['spend']}"
    if reading.measure == "income" or not vocab.left_out:
        return text
    if not reading.categories:
        return f"{text}; left out of totals: {', '.join(vocab.left_out)}"
    named = [name for name in reading.categories if name in vocab.left_out]
    if named:
        return f"{text}; counted here because you named it: {', '.join(named)}"
    return text


def _group_text(reading: FinanceReading) -> str:
    if reading.kind in RANKED and reading.group_by == "category":
        return "category (rows with no category are not ranked)"
    return reading.group_by or "not used"


def _months_text(months: Sequence[str]) -> str:
    if len(months) == 1:
        return months[0]
    first, last = months[0], months[-1]
    every = _months_between((int(first[:4]), int(first[5:])), (int(last[:4]), int(last[5:])))
    return f"{first} to {last}" if list(months) == every else ", ".join(months)


def _against_text(against: Against | None, vocab: Vocabulary) -> str:
    if against is None:
        return "not used"
    if against.days:
        return str(against.days).replace("..", " to ")
    if against.months:
        return _months_text(against.months)
    stores = _store_names(list(against.merchants or ()), "", vocab)
    named = [*(against.categories or ()), stores, *(against.accounts or ())]
    return ", ".join(name for name in named if name)


def _share_text(reading: FinanceReading) -> str:
    if reading.share_of is None:
        return "not used"
    if reading.share_of in ("spending", "income"):
        return f"all {reading.share_of}"
    return f"spending: {', '.join(getattr(reading, reading.share_of))}"


def show_fields(reading: FinanceReading, vocab: Vocabulary) -> tuple[ReadingField, ...]:
    """Every field, in a fixed order, defaults included: a field left out is one the person
    can't check."""
    months = _months_text(reading.months) if reading.months else "all dates"
    days = str(reading.days).replace("..", " to ") if reading.days else "not used"
    if reading.days:
        months = "not used"
    if reading.period_text:
        note = f" (from '{reading.period_text}')"
        months, days = (months, days + note) if reading.days else (months + note, days)
    kind_help = KIND_HELP.get(reading.kind, reading.kind)
    values = {
        "kind": f"{reading.kind} ({kind_help})",
        "measure": _measure_text(reading, vocab),
        "categories": _names(reading.categories, "any"),
        "merchants": _store_names(reading.merchants, "any", vocab),
        "accounts": _names(reading.accounts, "any"),
        "trips": _names(reading.trips, "any"),
        "months": months,
        "status": f"{reading.status} only" if reading.status else "posted and pending",
        "excluded_categories": _names(reading.excluded_categories, "none"),
        "excluded_merchants": _store_names(reading.excluded_merchants, "none", vocab),
        "min_amount": f"over {reading.min_amount}" if reading.min_amount is not None else "none",
        "days": days,
        "max_amount": f"under {reading.max_amount}" if reading.max_amount is not None else "none",
        "against": _against_text(reading.against, vocab),
        "share_of": _share_text(reading),
        "n": str(reading.n) if reading.n is not None else "not used",
        "group_by": _group_text(reading),
    }
    return tuple(
        ReadingField(name, values[name], reading.sources.get(name, "default"))
        for name in FIELD_HELP
    )


class FinanceReader:
    """The finance pack's reader: the harness's `Reader` protocol."""

    def __init__(
        self,
        vocab: Vocabulary,
        today: date,
        run: Callable[[str], ToolResult],
        unavailable: str | None = None,  # why the vocabulary could not be read
    ) -> None:
        self.vocab = vocab
        self.unavailable = unavailable
        self.today = today
        self._run = run

    def fields(self) -> Mapping[str, str]:
        return FIELD_HELP

    def structured(self, question: str, corrections: Mapping[str, str]) -> FinanceReading:
        return apply_corrections(
            read_question(question, self.vocab, self.today), corrections, self.vocab
        )

    def stated(self, reading: FinanceReading) -> Reading:
        """A reading that a screen states in full, with no question to read. Every field is shown,
        as for a question, and the same code builds the SQL."""
        if self.unavailable is not None:
            raise ReadingUnavailable(self.unavailable)
        whole = replace(reading, sources={name: "fixed" for name in FIELD_HELP})
        sql, missing = build_sql(whole, self.vocab)
        return Reading(fields=show_fields(whole, self.vocab), sql=sql, missing=tuple(missing))

    def rows_sql(self, reading: FinanceReading) -> str | None:
        return None if self.unavailable is not None else build_rows_sql(reading, self.vocab)

    def left_out(self, reading: FinanceReading) -> str:
        """What a person left out of what this reading counts, in words, or nothing."""
        return set_aside_text(set_aside(reading, self.vocab))

    def read(self, question: str, corrections: Mapping[str, str]) -> Reading:
        # Without the names, "found no category, merchant or account" would blame the question.
        if self.unavailable is not None:
            raise ReadingUnavailable(self.unavailable)
        reading = self.structured(question, corrections)
        sql, missing = build_sql(reading, self.vocab)
        return Reading(fields=show_fields(reading, self.vocab), sql=sql, missing=tuple(missing))

    def run(self, sql: str) -> ToolResult:
        return self._run(sql)
