"""Which of a bank's descriptions are the same store.

A bank writes one store in many ways: `BRIGHT BASKET #504`, `SQ *BRIGHT BASKET`,
`BRIGHTBASKET*133441`, `BRIGHT BASKET  1864 PORT ELLIS`. A total that counts one of them is wrong
and looks right. So this groups them, using only what the names themselves show.

It joins names only when it can say why. What looks alike but was not joined is kept too, and the
reading shows it, so the person can see what an answer does not count.
"""

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

# What a bank or a card reader writes in front of the store's name, as a pattern that means the
# same to Python and to Postgres.
_IN_FRONT = r"^((POS PURCHASE|PURCHASE|POS|REFUND)\s+|(SQ|TST) ?\*\s*)+(?=\w)"
_AT_THE_END = r"\s+REFUND$"
_REFERENCE = r"[*#]\S*\d\S*"  # an order or branch number, as in STORE*133441
_NUMBER = r"\s+\S*\d\S*"  # a later word with a digit in it. The first always stays: 7-ELEVEN.
# A cut-off name must be at least this long, in letters, before it is taken for a longer one.
_MIN_CUT = 8
# These follow a store's name because they are another business: Costco and Costco Gas.
_NOT_A_TOWN = frozenset(
    """
    auto bakery bar cafe car center centre delivery eats express fuel gas grill grocery home hotel
    insurance kitchen liquor market membership mobile music online optical parking pay pharmacy
    pizza plus prime pub restaurant rewards station store supermarket travel video wine
    """.split()  # noqa: SIM905 -- a word list reads better as a block of text
)
_ENOUGH_STORES = 2  # words after this many different stores' names are where the store is


def strip_controls(text: str) -> str:
    """Remove control and format characters (Unicode category C), keeping everything else.

    Category C covers terminal escapes, zero-width and bidirectional marks, and the rest of the
    invisible characters an attack row could hide behind.
    """
    return "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in text)


def normalize(text: str) -> str:
    """The description the views show: controls removed, NFKC, whitespace collapsed."""
    return " ".join(unicodedata.normalize("NFKC", strip_controls(text)).split())


def store_name(description: str) -> str:
    """`SQ *BRIGHT BASKET #12` -> `bright basket`. STORE_SQL does the same in the database."""
    text = " ".join(description.split())
    text = re.sub(_AT_THE_END, "", text, flags=re.IGNORECASE)
    text = re.sub(_IN_FRONT, "", text, flags=re.IGNORECASE)
    text = re.sub(_REFERENCE, " ", text).strip()
    text = re.sub(_NUMBER, "", text)
    return (" ".join(text.split()) or description.strip()).lower()


def name_start(description: str) -> str:
    """What stands before a branch or order number: `SQ *BLUE DOOR #12 TORONTO` -> `blue door`.
    Unlike store_name, this is text the description really holds, so a rule can look for it. A bare
    number may be part of the name, so it stays: `PIER 1 IMPORTS #12` -> `pier 1 imports`."""
    text = " ".join(description.split())
    text = re.sub(_AT_THE_END, "", text, flags=re.IGNORECASE)
    text = re.sub(_IN_FRONT, "", text, flags=re.IGNORECASE)
    return re.split(_REFERENCE, text)[0].strip().lower()


def _store_sql() -> str:
    text = r"regexp_replace(btrim(description), '\s+', ' ', 'g')"
    text = f"regexp_replace({text}, '{_AT_THE_END}', '', 'i')"
    text = f"regexp_replace({text}, '{_IN_FRONT}', '', 'i')"
    text = f"btrim(regexp_replace({text}, '{_REFERENCE}', ' ', 'g'))"
    text = f"regexp_replace({text}, '{_NUMBER}', '', 'g')"
    text = rf"btrim(regexp_replace({text}, '\s+', ' ', 'g'))"
    return f"lower(coalesce(nullif({text}, ''), btrim(description)))"


# store_name() in SQL. A query then names each way of writing a store once, not each order number.
STORE_SQL = _store_sql()


def _letters(name: str) -> str:
    return "".join(c for c in name if c.isalnum())


def _cut_inside_a_word(short: str, name: str) -> bool:
    """Whether `short` is `name` cut off partway through a word, as banks do at 16 letters. Cut
    after a whole word, it may be another store: Canadian Tire and Canadian Tire Gas."""
    letters = _letters(short)
    if len(letters) < _MIN_CUT or not _letters(name).startswith(letters):
        return False
    ends: set[int] = set()
    at = 0
    for word in re.findall(r"[^\W_]+", name):
        at += len(word)
        ends.add(at)
    return len(letters) not in ends


@dataclass(frozen=True)
class Stores:
    spellings: dict[str, tuple[str, ...]]  # store -> every description that means it
    similar: dict[str, tuple[str, ...]]  # store -> names like it that are counted apart


@dataclass(frozen=True)
class Same:
    """Names that a person said are one store, and what to call it (ADR 0042)."""

    store: str
    names: Sequence[str]


def group_stores(descriptions: Iterable[str], same: Sequence[Same] = ()) -> Stores:
    """`same` is what a person approved, oldest first. It comes last, so it can join more and never
    changes what the names show by themselves."""
    written: defaultdict[str, list[str]] = defaultdict(list)
    for description in sorted(set(descriptions)):
        written[store_name(description)].append(description)

    # Names with the same letters are one: `pebble,pine&co` and `pebble, pine & co`. The one with
    # the most words reads best.
    alike_letters: defaultdict[str, list[str]] = defaultdict(list)
    for name in written:
        alike_letters[_letters(name) or name].append(name)
    means = {
        name: max(names, key=lambda n: (len(n.split()), -len(n), n))
        for names in alike_letters.values()
        for name in names
    }

    # A town at the end: words that follow the names of several different stores.
    names = sorted(set(means.values()))
    known = set(names)
    follows: defaultdict[str, set[str]] = defaultdict(set)
    for name in names:
        words = name.split()
        for size in range(1, len(words)):
            start, rest = " ".join(words[:size]), words[size:]
            if start in known and rest[0].isalpha() and not _NOT_A_TOWN.intersection(rest):
                follows[" ".join(rest)].add(start)
    town_of: dict[str, str] = {}
    for town, stores in follows.items():
        if len(stores) >= _ENOUGH_STORES:
            for store in stores:
                town_of[f"{store} {town}"] = store
    full = [name for name in names if name not in town_of]
    # A name cut short, if only one store's name begins that way.
    cut: dict[str, str] = {}
    alike: defaultdict[str, list[str]] = defaultdict(list)  # or a long list takes seconds
    for name in full:
        alike[_letters(name)[:_MIN_CUT]].append(name)
    for name in full:
        near = alike[_letters(name)[:_MIN_CUT]]
        longer = [other for other in near if other != name and _cut_inside_a_word(name, other)]
        whole = [o for o in longer if not any(p != o and _cut_inside_a_word(o, p) for p in longer)]
        if len(whole) == 1:
            cut[name] = whole[0]

    groups: defaultdict[str, list[str]] = defaultdict(list)
    for name, spelled in written.items():
        store = means[name]
        store = town_of.get(store, store)
        groups[cut.get(store, store)] += spelled
    if same:
        groups = _joined(groups, same)
    spellings = {store: tuple(sorted(groups[store])) for store in sorted(groups)}
    return Stores(spellings, _look_alikes(spellings))


def _joined(groups: dict[str, list[str]], same: Sequence[Same]) -> defaultdict[str, list[str]]:
    """Put together the groups that share a match. Two matches with a name in common make one store,
    called what the newest of them says."""
    group_of = {store_name(d): store for store, spelled in groups.items() for d in spelled}
    part_of: dict[str, str] = {}

    def whole(name: str) -> str:
        name = group_of.get(name, name)
        while name in part_of:
            name = part_of[name]
        return name

    called: dict[str, str] = {}
    for one in same:
        top = whole(one.store)
        for name in one.names:
            if (other := whole(name)) != top:
                part_of[other] = top
        called[top] = one.store
    joined: defaultdict[str, list[str]] = defaultdict(list)
    for store, spelled in groups.items():
        top = whole(store)
        joined[called.get(top, top)] += spelled
    return joined


def _look_alikes(spellings: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
    """Stores where one name begins with the other's. Grouped by first letters, so that a long
    list is not compared pair by pair."""
    letters = {store: _letters(store) for store in spellings}
    counts = Counter(text[:4] for text in letters.values())
    near: defaultdict[str, list[str]] = defaultdict(list)
    for text in letters.values():
        if counts[text[:4]] > 1:
            near[text[:4]].append(text)
    by_letters = {text: store for store, text in letters.items()}
    found: dict[str, tuple[str, ...]] = {}
    for store, text in letters.items():
        others = [
            by_letters[other]
            for other in near[text[:4]]
            if other != text
            and len(min(text, other, key=len)) >= 4
            and (other.startswith(text) or text.startswith(other))
        ]
        if others:
            found[store] = tuple(sorted(others))
    return found
