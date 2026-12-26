"""Finding the name of a trip or project in a question.

"Lisbon" may be a trip, a store and a town. The name alone is enough only when nothing else has it.
With "trip", "project" or "holiday" beside it, it is the trip.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

# What a trip's name means besides: a name of its own, such as a store or a month, or part of one.
Means = Literal["name", "part"] | None

NOUN = r"(?:trips?|projects?|holidays?|vacations?|renovations?|weekend away)"
# "On our trip", with no name that is known. "My Costco trips" is a way to say shopping.
_NOT_KNOWN = re.compile(
    rf"\b(?:on|for|during|of|from)\s+(?:the|our|my|that|this)\s+(?:\w+\s+){{0,3}}?{NOUN}\b"
)
MARK = "zztripzz"
_BEFORE = r"(?:(?:on|in|for|during|of|from|at|to|is|was|were|by)\s+)?"
_ARTICLE = r"(?:(?:the|our|my|that|this)\s+)?"
_LEFT_OUT = re.compile(
    r"\b(?:not|no|except|besides|without|outside|excluding|leaving|leave|ignoring|minus|before"
    r"|after|since|until|till|than|other|aside|apart|beyond|versus|vs|compared?)\b"
    rf"(?:\W+\w+){{0,3}}?\W+{MARK}"
    rf"|{MARK}\s+(?:aside|excluded|not included|left out)\b"
)
_JOINED = re.compile(
    rf"{MARK}\s*(?:,\s*)?(?:and|or|plus|&|/|as well as|with)\s+(?!all\b|everything\b)\w"
    rf"|\w\s*(?:,\s*)?(?:\band|\bor|\bplus|&|/|\bas well as)\s+{MARK}"
)


@dataclass(frozen=True)
class FoundTrips:
    rest: str  # the question without them
    names: tuple[str, ...]
    problem: str | None = None


def _core(name: str) -> str:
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
    for name in sorted(trips, key=lambda name: (-len(_core(name)), name)):
        said = r"\s+".join(re.escape(word) for word in _core(name).split())
        word = rf"(?<![\w-]){said}(?:'s)?(?![\w-])"
        with_noun = re.compile(
            rf"{_ARTICLE}(?:{NOUN}\s+(?:to|in)\s+{word}|{word}\s+{NOUN}\b|\bproject\s+{word})"
        )
        changed, times = with_noun.subn(MARK, text)
        bare = re.compile(rf"{_ARTICLE}{word}")
        longer = [span for span in spans(changed) if span[1] - span[0] > len(_core(name))]
        inside = [m.span() for m in bare.finditer(changed)]
        if inside and not any(a < end and start < b for start, end in inside for a, b in longer):
            also = means(_core(name))
            if also is None:
                changed, more = bare.subn(MARK, changed)
                times += more
            elif also == "part" and not times:
                problem = f"'{_core(name)}' may be a trip or a store; say 'the {_core(name)} trip'"
        if times:
            found.append(name)
            text = changed
    # "On my Costco trips" names what it is about.
    if problem is None and any(not spans(m.group()) for m in _NOT_KNOWN.finditer(text)):
        problem = "could not tell which trip is meant"
    # "Lisbon and Porto" are two trips together. "Lisbon or Porto" is a comparison.
    text = re.sub(rf"{MARK}(?:\s*(?:,|and|&|,\s*and)\s*{MARK})+", MARK, text)
    if _LEFT_OUT.search(text):
        problem = "a trip can't be left out, or compared, yet"
    elif _JOINED.search(text):
        problem = "could not read a trip in a list with something else"
    elif text.count(MARK) > 1:
        problem = "could not tell which trip is meant"
    return FoundTrips(re.sub(rf"{_BEFORE}{MARK}", " ", text), tuple(sorted(found)), problem)
