"""Finds quotes of private text, so that a trace never holds a second copy of it.

Private text is a member's memory, and what a `sensitive` tool was given or returned. The trace
hashes a model's prose once it has read any of that (see loop.py). This is for what is worth
keeping readable, such as SQL. See docs/adr/0020-private-text-stays-out-of-traces.md.

It finds quotes, not meaning: a paraphrase, a translation or a spelled-out word gets past it.
"""

import itertools
import re
from collections.abc import Mapping, Sequence
from typing import Any, cast

HIDDEN = "[private]"
_WORD = re.compile(r"\w+")
_LETTERS = re.compile(r"[^\W\d_]{3}")


class PrivateText:
    """Two words in a row from a private text are a quote. So is all of a one-word text.

    One shared word is not: "groceries" in a note would then blank half of every query. Case and
    punctuation don't count, so a quote is found inside SQL or JSON.
    """

    def __init__(self) -> None:
        self._pairs: set[tuple[str, str]] = set()
        self._words: set[str] = set()

    def add(self, value: Any) -> None:
        """Remember every string in a JSON-like value, including keys."""
        if isinstance(value, str):
            words = [match.group().casefold() for match in _WORD.finditer(value)]
            if len(words) == 1 and len(words[0]) >= 3:
                self._words.add(words[0])
            # Two bare numbers are most of a date, which is nobody's secret.
            pairs = itertools.pairwise(words)
            self._pairs.update(pair for pair in pairs if any(_LETTERS.search(w) for w in pair))
        elif isinstance(value, Mapping):
            for key, item in cast(Mapping[Any, Any], value).items():
                self.add(str(key))
                self.add(item)
        elif isinstance(value, Sequence) and not isinstance(value, bytes):
            for item in cast(Sequence[Any], value):
                self.add(item)

    def hide(self, text: str) -> str:
        """The text, with each quote replaced."""
        matches = list(_WORD.finditer(text))
        words = [match.group().casefold() for match in matches]
        quoted = [word in self._words for word in words]
        for index in range(len(words) - 1):
            if (words[index], words[index + 1]) in self._pairs:
                quoted[index] = quoted[index + 1] = True
        parts: list[str] = []
        end = 0
        for index, match in enumerate(matches):
            if not quoted[index]:
                continue
            if index == 0 or not quoted[index - 1]:
                parts += [text[end : match.start()], HIDDEN]
            end = match.end()  # what lies between two quoted words goes too
        return "".join([*parts, text[end:]])
