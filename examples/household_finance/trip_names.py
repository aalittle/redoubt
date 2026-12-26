"""Finding the name of a trip or project in a question.

"Lisbon" may be a trip, a store and a town. The name alone is enough only when nothing else has it.
With "trip", "project" or "holiday" beside it, it is the trip.

A question about a trip is read only if every word in it is one that is known here. "Everything but
Lisbon" and "dining instead of Lisbon" have no pattern in common, but each has a word that isn't.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from household_finance.days import MONTHS, NUMBERS

# What a trip's name means besides: a name of its own, such as a store or a month, or part of one.
Means = Literal["name", "part"] | None

NOUN = r"(?:trips?|projects?|holidays?|vacations?|renovations?)"
ONE = r"(?:trip|project|holiday|vacation|renovation)"
# "On our trip", with no name that is known. "My Costco trips" is a way to say shopping.
_NOT_KNOWN = re.compile(
    rf"\b(?:on|for|during|of|from)\s+(?:the|our|my|that|this|a|an|last)\s+(?:\w+\s+){{0,3}}?{NOUN}\b"
    r"(?:\s+(?:to|in)\s+[\w ]+)?"
)
MARK, NAME = "zztripzz", "zznamezz"
_BEFORE = r"(?:(?:on|in|for|during|of|from|at|to|is|was|were|by)\s+)?"
_ARTICLE = r"(?:(?:the|our|my|that|this)\s+)?"
# "Except dining" leaves out a name that the reader knows how to leave out.
_WITHOUT_A_NAME = re.compile(
    rf"\b(?:except(?: for)?|excluding|without|not including|not counting)\s+(?:the\s+)?{NAME}\b"
)
_JOIN = r"(?:[,;&/]|\b(?:and|or|plus|with)\b)"
_JOINED = re.compile(
    rf"(?:{MARK}(?:(?!{NAME}|{MARK}).)*{_JOIN}(?:(?!{NAME}|{MARK}).)*{NAME})"
    rf"|(?:{NAME}(?:(?!{NAME}|{MARK}).)*{_JOIN}(?:(?!{NAME}|{MARK}).)*{MARK})"
)
_TOGETHER = re.compile(rf"{MARK}(?:\s*,\s*{MARK})*(?:\s*,?\s*(?:and|&)\s*{MARK})+")
_KNOWN = frozenset(
    """
    a all altogether am an and any are at average be been biggest bought break breakdown broken buy
    by categories category charge charges cheapest cost costing costs count did do does down each
    during everything expense expenses far for from get give go had has have highest how i i've
    in is it item items largest last list lots many me merchant merchants money month months monthly
    expensive most much my number of on one our over overall paid pay per place places please
    purchase purchases quarter quarters refund refunded refunds shop shops show single smallest
    so spend spending spent store stores sum tell that the there this to together top total totals
    transactions us was we we've were what what's whats where which year years
    """.split()  # noqa: SIM905
) | {*MONTHS, *NUMBERS}


@dataclass(frozen=True)
class FoundTrips:
    rest: str  # the question without them
    names: tuple[str, ...]
    problem: str | None = None


def core(name: str) -> str:
    """`The Lisbon trip` -> `lisbon`, so that it is found however it is said."""
    text = re.sub(rf"^(?:the|our|my)\s+|\s+{NOUN}$", "", name.lower())
    return re.sub(rf"^{NOUN}\s+(?:to|in)\s+", "", text) or name.lower()


def read_trips(
    question: str,
    trips: Sequence[str],
    means: Callable[[str], Means],
    spans: Callable[[str], Sequence[tuple[int, int]]],
) -> FoundTrips:
    """The trips named in a question in lower case. `spans`: where a text has the names of stores,
    categories and accounts, because "Tim" is no trip in "Tim Hortons"."""
    if not trips:
        return FoundTrips(question, ())
    found: list[str] = []
    problem = None
    text = question
    # The longest first: "Lisbon 2025" is not "Lisbon".
    for name in sorted(trips, key=lambda name: (-len(core(name)), name)):
        words, also = core(name), means(core(name))
        said = r"\s+".join(re.escape(word) for word in words.split())
        word = rf"(?<![\w-]){said}(?:'s)?(?![\w-])"
        # "How many trips to Starbucks" and "a vacation in May" are not about a trip of that name.
        to = rf"{NOUN}\s+(?:to|in)" if also is None else rf"(?:the|our|my|that|this)\s+{ONE}\s+to"
        with_noun = re.compile(rf"{_ARTICLE}(?:{to}\s+{word}|{word}\s+{NOUN}\b|\bproject\s+{word})")
        changed, times = _marked(with_noun, text, spans, len(words))
        bare = re.compile(rf"{_ARTICLE}{word}")
        if also is None:
            changed, more = _marked(bare, changed, spans, len(words))
            times += more
        elif also == "part" and not times and _marked(bare, changed, spans, len(words))[1]:
            problem = f"'{words}' may be a trip or a store; say 'the {words} trip'"
        if times:
            found.append(name)
            text = changed
        elif also is None and _partly(words, _hidden(text, spans), means):
            problem = f"part of a trip's name; say all of it: {name}"
    # "On my Costco trips" names what it is about.
    if problem is None and any(not spans(m.group()) for m in _NOT_KNOWN.finditer(text)):
        problem = "could not tell which trip is meant"
    if not found:
        return FoundTrips(question, (), problem)
    # "Lisbon and Porto" are two trips together. "Lisbon or Porto" is a comparison.
    text = _TOGETHER.sub(MARK, text)
    named = _WITHOUT_A_NAME.sub(" ", _hidden(text, spans))
    known = {MARK, NAME, *_KNOWN}
    odd = [w for w in re.findall(r"[^\W_]+(?:'[^\W_]+)*", named) if w not in known]
    odd = [w for w in odd if not re.fullmatch(r"20\d\d|\d{1,2}|q[1-4]", w)]
    if odd:
        problem = f"could not read '{odd[0]}' in a question about a trip"
    elif _JOINED.search(named):
        problem = "could not read a trip in a list with something else"
    elif text.count(MARK) > 1:
        problem = "could not tell which trip is meant"
    return FoundTrips(re.sub(rf"{_BEFORE}{MARK}", " ", text), tuple(sorted(found)), problem)


def _hidden(text: str, spans: Callable[[str], Sequence[tuple[int, int]]]) -> str:
    """The text with one word in place of each name."""
    out, upto = "", 0
    for start, end in sorted(spans(text), key=lambda span: (span[0], -span[1])):
        if start >= upto:
            out, upto = f"{out}{text[upto:start]}{NAME}", end
    return out + text[upto:]


def _marked(
    pattern: re.Pattern[str],
    text: str,
    spans: Callable[[str], Sequence[tuple[int, int]]],
    length: int,
) -> tuple[str, int]:
    """The text with the trip marked, and how often. Not where it is part of a longer name."""
    longer = [(a, b) for a, b in spans(text) if b - a > length]
    times = 0
    for m in reversed(list(pattern.finditer(text))):
        if not any(a < m.end() and m.start() < b for a, b in longer):
            text, times = f"{text[: m.start()]}{MARK}{text[m.end() :]}", times + 1
    return text, times


def _partly(words: str, text: str, means: Callable[[str], Means]) -> bool:
    """Whether the question has what is particular in a trip's name, and not all of it: "Lisbon"
    where the trip is "Lisbon 2025"."""
    telling = [word for word in words.split() if means(word) is None]
    said = set(re.findall(r"[^\W_]+", text))
    return bool(telling) and all(word in said for word in telling)
