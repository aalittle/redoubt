"""Three kinds of question that need two totals: a difference, a share, and what was left over.

`reading.py` finds the names first, and hides each behind a placeholder. This module cuts what is
left at the words that join the two sides, such as "than", and reads each side alone. It answers
only when every other word is one that it knows: "more at Costco than at Wallmart" must not become
a question about Costco. See ADR 0061.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

from household_finance.days import Days, NoSuchDay, read_days

Names = dict[str, tuple[str, ...]]  # field -> names

COMPARED = re.compile(r"\bthan\b|\bvs\b\.?|\bversus\b|\bcompared? (?:to|with)\b")
BETWEEN = re.compile(r"\bdifference\b.*?\bbetween\b|\bcompar(?:e|ing)\b")
EITHER = re.compile(r"\b(?:more|less|higher|lower|bigger|smaller)\b")
MOVED = re.compile(
    r"\b(?:go|goes|going|gone|went) (?:up|down)\b|\b(?:increased?|decreased?|rise|rose|drop|dropped"
    r"|fell|fall by)\b"
)
FROM_TO = re.compile(r"\b(?:from\b(.*?)\bto|between\b(.*?)\band)\b(.*)")
FEWER = re.compile(r"\b(?:less|lower|smaller|cheaper|down|decreased?|drop|dropped|fell|fall by)\b")
OTHERWISE = re.compile(  # words that make it another question than one sum minus another
    r"\b(?:average|usual|usually|typical|normal|budget|how many|how often|times|purchases|visits?"
    r"|transactions|charges|each|every|per|biggest|largest|smallest|highest|lowest|which months?"
    r"|what months?|months did|most|least|a (?:month|week|day|year))\b"
)
SHARE = re.compile(
    r"\b(?:percent|percentage|proportion|portion|fraction)\b|\b(?:share|slice) of\b|%"
)
WHOLE = re.compile(
    r"(?:\b(?:percent|percentage|proportion|portion|fraction|share|slice|makes? up)|%)"
    r"\s+(?:out )?of\s+(.*?)"
    r"(?:\b(?:was|were|is|are|went|goes|go|came|comes|did|do|does|have|has)\b|[?.;]|$)"
)
OUT_OF = re.compile(r"\s*(?:out )?of\s+([^,]*),")  # "Out of what I spent on food, what percent"
ONLY_ALL = re.compile(  # "of my spending on groceries": the names after "on" are the part
    r"(?:(?:my|our|the|all|total|overall|household)\s+)*(?:spending|spend|money|expenses)\s+"
    r"(?:on|at|for|in)\b"
)
EARNED = re.compile(
    r"\b(?:income|earn|earned|earnings|paycheques?|paychecks?|salary|pay|made|make|take-home"
    r"|(?:bring|brought|take|took) in)\b"
)
INCOME = re.compile(r"\b(?:income|earnings|paycheques?|paychecks?|salary|pay|take-home|wages)\b")
SPENT = re.compile(r"\b(?:spen[dt]|spending|expenses|costs?)\b")
LEFT_OVER = re.compile(
    r"\b(?:left ?over|left of (?:my|our|the) (?:pay|income|salary|paycheques?|paychecks?|earnings)"
    r"|net (?:income|savings)|(?:did|have|do) (?:i|we) (?:save|saved|(?:keep|kept)(?! \w+ing\b))"
    r"|(?:was|were|is|have|had|did i have|did we have) (?:there )?(?:\w+ )?left"
    r"(?= (?:over|after|at the end|in|from|last|this|for)\b|\s*[?.]|\s*$)"
    r"|come out ahead|break even)\b"
)
JOINS_INCOME = re.compile(
    r"\b(?:than|minus|versus|vs|compared?|difference|exceed|once"
    r"|less (?:my |our |all )?(?:spending|expenses|what))\b"
)
AHEAD = re.compile(r"\bleft to spend\b|\bbudget\b|\bwill\b|\bgoing to\b")
BEFORE = re.compile(
    r"\b(?:the )?(?:month|year) before(?: (?:that|it))?\b|\b(?:previous|prior) (?:month|year)\b"
)
YEAR_AGO = re.compile(
    r"\b(?:the )?same (?:month|time|period|quarter) (?:last year|a year (?:ago|earlier|before))\b"
    r"|\b(?:the )?year (?:before|earlier)\b|\ba year (?:ago|earlier|before)\b"
)
KNOWN = frozenset(
    """
    percent percentage proportion portion fraction
    money whats hows weve ive extra slice out expensive everything bring brought pay wages
    difference compare compared comparing vs versus than
    bigger smaller higher lower cheaper income earn earned earnings paycheque paycheques paycheck
    paychecks salary take-home expenses spend spent spending household ahead save saved keep kept
    net savings leftover get up down increase increased decrease decreased rise rose drop
    dropped fell exactly make made makes making goes going go fewer gap
    """.split()  # noqa: SIM905
)
HIDDEN = r"qxz[a-z]+qxz"
LEFT_WORDS = frozenset(
    "left minus end ended bills once off take taken taking u work remaining over".split()  # noqa: SIM905
)
CANT = "comparisons between two things can't be read yet"


class NotRead(ValueError):
    """Why a question that has one of these shapes can't be answered."""


class Hidden(Protocol):
    """What `reading.py` found: the question with its names hidden, and the names."""

    @property
    def text(self) -> str: ...

    def within(self, text: str) -> Names: ...


@dataclass(frozen=True)
class Period:
    months: tuple[str, ...] | None = None
    days: Days | None = None
    words: str = ""

    def __bool__(self) -> bool:
        return self.months is not None or self.days is not None

    def same(self, other: "Period") -> bool:
        return (self.months, self.days) == (other.months, other.days)


class PeriodReader(Protocol):
    def __call__(self, question: str, today: date) -> tuple[list[str] | None, str, str | None]: ...


@dataclass(frozen=True)
class Side:
    names: Names = field(default_factory=dict[str, tuple[str, ...]])
    period: Period = field(default_factory=Period)


def read_side_period(text: str, today: date, read_period: PeriodReader) -> Period:
    try:
        if found := read_days(text, today):
            return Period(days=found[0], words=found[1])
    except NoSuchDay as error:
        raise NotRead(f"could not read the days in '{error}'") from None
    months, words, why = read_period(text, today)
    if why:
        raise NotRead(why)
    return Period(tuple(months), words=words) if months else Period()


def is_difference(text: str) -> bool:
    either = EITHER.search(text) and re.search(rf"{HIDDEN}[^?.]*\bor\b[^?.]*{HIDDEN}", text)
    return either is not None or any(p.search(text) for p in (BETWEEN, MOVED))


def is_left_over(rest: str) -> bool:
    if AHEAD.search(rest):
        return False
    both = EARNED.search(rest) and SPENT.search(rest) and JOINS_INCOME.search(rest)
    return LEFT_OVER.search(rest) is not None or (both is not None and not SHARE.search(rest))


def _shift(months: tuple[str, ...], back: int) -> tuple[str, ...]:
    found: list[str] = []
    for month in months:
        index = int(month[:4]) * 12 + int(month[5:]) - 1 - back
        found.append(f"{index // 12:04d}-{index % 12 + 1:02d}")
    return tuple(found)


def _cut(text: str) -> tuple[str, str] | None:
    """The two sides, each with the words around it."""
    if m := COMPARED.search(text):
        left, right = text[: m.start()], text[m.end() :]
    elif MOVED.search(text) and (m := FROM_TO.search(text)):
        left, right = f"{text[: m.start()]} {m.group(3)}", m.group(1) or m.group(2)
    elif m := BETWEEN.search(text):
        join = re.search(r"\band\b|\bto\b|\bwith\b", text[m.end() :])
        if join is None:
            return None
        left, right = text[: m.end() + join.start()], text[m.end() + join.end() :]
    elif EITHER.search(text) and (m := re.search(r"\bor\b", text)):
        left, right = text[: m.start()], text[m.end() :]
    else:
        return None
    return None if COMPARED.search(right) else (left, right)


def _periods(
    left: str, right: str, today: date, read_period: PeriodReader
) -> tuple[Period, Period]:
    here = read_side_period(left, today, read_period)
    ago = YEAR_AGO.search(right)
    before = BEFORE.search(right)
    if ago or before:
        if not here.months:
            raise NotRead("could not tell which period to compare with")
        year = ago or (before and "year" in before.group(0))
        # A year before a year, or a month before a month. A month before a quarter means nothing.
        if not ago and len(here.months) != (12 if year else 1):
            raise NotRead("could not tell which period to compare with")
        words = (ago or before or right)[0]
        return here, Period(_shift(here.months, 12 if year else 1), words=words)
    there = read_side_period(right, today, read_period)
    if here and there and (here.days is None) != (there.days is None):
        raise NotRead("one side is whole months, and the other is not")
    # "This October than last October"
    if here and here.same(there) and here.months and there.words.startswith("last "):
        there = Period(_shift(here.months, 12), words=there.words)
    return here, there


def _unknown(text: str, known: frozenset[str], periods: tuple[Period, ...]) -> str | None:
    for period in periods:
        if period.words:
            text = text.replace(period.words, " ")
    text = re.sub(r"'s\b", " ", re.sub(r"qxz[a-z]+qxz", " ", text))
    for word in re.findall(r"[^\W_]+(?:['-][^\W_]+)*", text):
        year = re.fullmatch(r"20\d\d", word) and any(p.words or p.months for p in periods)
        if word not in known and word not in KNOWN and not year:
            return word
    return None


def read_left_over(
    hidden: Hidden, today: date, read_period: PeriodReader, known: frozenset[str]
) -> Period:
    """The one period that it is asked for. Income and spending have to be of the same one."""
    text = hidden.text
    if SHARE.search(text):
        raise NotRead("a percentage of what was left over can't be read yet")
    if OTHERWISE.search(text):
        raise NotRead("what was left over can be read for one period, and not for each")
    cut = _cut(text)
    if LEFT_OVER.search(text) and (cut or EITHER.search(text) or MOVED.search(text)):
        raise NotRead("what was left over can't be compared yet")
    if cut:
        here, there = _periods(*cut, today, read_period)
        if here and there and not here.same(there):
            raise NotRead("the two sides are of two periods")
    period = read_side_period(text, today, read_period)
    if not period:
        raise NotRead("what was left over needs a period, such as a month")
    if (word := _unknown(text, known | LEFT_WORDS, (period,))) is not None:
        raise NotRead(f"could not read '{word}' in a question about what was left over")
    return period


def read_difference(
    hidden: Hidden, today: date, read_period: PeriodReader, known: frozenset[str]
) -> tuple[Side, Side]:
    """What is compared, and with what. Each has every name and the period that count for it."""
    cut = _cut(hidden.text)
    if cut is None or OTHERWISE.search(hidden.text):
        raise NotRead(CANT)
    if COMPARED.search(hidden.text) and MOVED.search(hidden.text):
        raise NotRead("one change can't be compared with another yet")
    left, right = cut
    here, there = _periods(left, right, today, read_period)
    if (word := _unknown(hidden.text, known, (here, there))) is not None:
        raise NotRead(f"{CANT}, and '{word}' is not a known name")
    mine, other = _names(hidden, left), _names(hidden, right)
    both = [name for name in mine if name in other and mine[name] != other[name]]
    # "Dining, groceries or gas" has three sides.
    if COMPARED.search(hidden.text) is None and (
        any(len(names[name]) > 1 for names in (mine, other) for name in both)
        or any(p.months and (not p.words or "," in p.words) for p in (here, there))
    ):
        raise NotRead("only two things can be compared")
    if here and there and not here.same(there):
        if both or (mine and other and mine != other):
            raise NotRead("the two sides differ in more than one way")
        shared = {**mine, **other}
        one, two = Side(shared, here), Side(shared, there)
    else:
        period = here or there
        if len(both) == 1:
            shared = {**other, **mine}
            one, two = Side(shared, period), Side({**shared, both[0]: other[both[0]]}, period)
        elif not both and len(mine) == 1 and len(other) == 1 and mine != other:
            one, two = Side(mine, period), Side(other, period)
        else:
            raise NotRead("could not tell what the two sides are")
    less = FEWER.search(left) and not re.search(r"\bmore\b", left)
    return (two, one) if less else (one, two)


def _names(hidden: Hidden, text: str) -> Names:
    names = hidden.within(text)
    spending = tuple(name for name in names.pop("categories", ()) if name != "Income")
    return {**names, "categories": spending} if spending else names


def read_share(hidden: Hidden, period: Period, known: frozenset[str], narrowed: bool) -> str:
    """What the larger total keeps: "spending", "income", or the one field whose names it has.
    `narrowed` is whether an amount narrows the part."""
    text = hidden.text
    if any(p.search(text) for p in (COMPARED, MOVED, BETWEEN, EITHER)):
        raise NotRead("a change as a percentage can't be read yet")
    if OTHERWISE.search(text.replace("purchases", " ") if narrowed else text):
        raise NotRead("this kind of percentage can't be read yet")
    if (word := _unknown(text, known, (period,))) is not None:
        raise NotRead(f"could not read the percentage: '{word}' is not a known name")
    every = _names(hidden, text)
    m = WHOLE.search(text) or OUT_OF.match(text)
    if m is None and re.search(r"\bout of\b", text):
        raise NotRead("could not tell what the percentage is of")
    whole = m.group(1) if m else ""
    after = text[m.end(1) :] if m else text
    if "Income" in hidden.within(whole).get("categories", ()) or INCOME.search(whole):
        if not every or re.search(r"\bfrom\b", after):
            raise NotRead("could not tell what part of the income is meant")
        return "income"
    if INCOME.search(text) or "Income" in hidden.within(text).get("categories", ()):
        raise NotRead("could not tell what the percentage is of")
    # With no verb, "spending on groceries" says both. With one, the part must come after it.
    says_both = ONLY_ALL.match(whole) and re.match(r"\s*(?:[?.;]|$)", after)
    kept = {} if says_both else _names(hidden, whole)
    if len(kept) > 1 or any(kept[name] != every[name] for name in kept):
        raise NotRead("could not tell what the percentage is of")
    if len(every) == len(kept) and not narrowed:
        raise NotRead("could not tell what part is meant")
    return next(iter(kept), "spending")
