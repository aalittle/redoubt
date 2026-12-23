"""Finds quotes of private text, so that a trace never holds a second copy of it.

Private text is a member's memory, and what a `sensitive` tool was given or returned. The trace
hashes a model's prose once it has read any of that (see loop.py). This is for what is worth
keeping readable, such as SQL. See docs/adr/0020-private-text-stays-out-of-traces.md.

It finds quotes, not meaning: a paraphrase, a translation or a spelled-out word gets past it.
"""

import itertools
import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple, cast

HIDDEN = "[private]"
# Japanese, Chinese and Thai put no spaces between words, so there each letter counts as a word.
_NO_SPACES = "\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff"
# An underscore joins words in SQL, so it is not part of one.
_WORD = re.compile(rf"[{_NO_SPACES}]|[^\W_{_NO_SPACES}]+")
_YEAR = re.compile(r"(19|20)\d\d")


class _Word(NamedTuple):
    text: str
    start: int  # where it is in the text as it was written
    end: int


def _words(text: str) -> list[_Word]:
    """The words, without the differences in case and in how Unicode spells the same letter."""
    plain: list[str] = []
    places: list[tuple[int, int]] = []  # for each character of `plain`, what it came from
    start = 0
    while start < len(text):
        end = start + 1
        while end < len(text) and unicodedata.combining(text[end]):  # an accent on its own
            end += 1
        letters = unicodedata.normalize("NFKC", text[start:end]).casefold()
        plain.append(letters)
        places += [(start, end)] * len(letters)
        start = end
    return [
        _Word(match.group(), places[match.start()][0], places[match.end() - 1][1])
        for match in _WORD.finditer("".join(plain))
    ]


def _part_of_a_date(first: str, second: str) -> bool:
    """As in 2026-01 or 10:05. Most dates are nobody's secret, and half the queries hold one."""
    if not (first.isdecimal() and second.isdecimal()):
        return False
    short = [len(number) <= 2 for number in (first, second)]
    return all(short) or (any(short) and any(_YEAR.fullmatch(number) for number in (first, second)))


class PrivateText:
    """Two words in a row from a private text are a quote. So is all of a one-word text.

    One shared word is not: "groceries" in a note would then blank half of every query. Case and
    punctuation don't count, so a quote is found inside SQL or JSON.
    """

    def __init__(self) -> None:
        self._pairs: set[tuple[str, str]] = set()
        self._single: set[str] = set()

    def add(self, value: Any) -> None:
        """Remember every string in a JSON-like value, including keys."""
        if isinstance(value, str):
            words = [word.text for word in _words(value)]
            if len(words) == 1 and len(words[0]) >= 3:
                self._single.add(words[0])
            pairs = itertools.pairwise(words)
            self._pairs.update(pair for pair in pairs if not _part_of_a_date(*pair))
        elif isinstance(value, Mapping):
            for key, item in cast(Mapping[Any, Any], value).items():
                self.add(str(key))
                self.add(item)
        elif isinstance(value, Sequence) and not isinstance(value, bytes):
            for item in cast(Sequence[Any], value):
                self.add(item)

    def hide(self, text: str) -> str:
        """The text, with each quote replaced."""
        if not self._pairs and not self._single:
            return text
        words = _words(text)
        quoted = [word.text in self._single for word in words]
        for index in range(len(words) - 1):
            if (words[index].text, words[index + 1].text) in self._pairs:
                quoted[index] = quoted[index + 1] = True
        parts: list[str] = []
        end = 0
        for index, word in enumerate(words):
            if not quoted[index]:
                continue
            if index == 0 or not quoted[index - 1]:
                parts += [text[end : word.start], HIDDEN]
            end = word.end  # what lies between two quoted words goes too
        return "".join([*parts, text[end:]])
