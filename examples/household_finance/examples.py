"""What the local model is shown of how this household files, so that it can file the same way.

The model never learns: its weights stay as they came. What it can do is read. So each batch comes
with stores the household has filed, and with the categories somebody has rejected. ADR 0040.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

import psycopg
from psycopg.rows import TupleRow

from household_finance.kinds import OpenStore, shop_names, shop_of

Connection = psycopg.Connection[TupleRow]

MOST = 40  # examples in one batch. More would crowd out the stores it is asked about
ALIKE = 2  # filed stores with a word in common, for each store that is asked about
TYPICAL = 2  # filed stores for each category
_WORD = re.compile(r"[^\W\d_]{4,}")


@dataclass(frozen=True)
class Filed:
    """A store whose purchases all have one category."""

    store: str
    category: str
    transactions: int
    ways: tuple[str, ...]  # "in", "out" or both, as in OpenStore
    guessed: bool = False  # some of them got it because a person approved the model's own guess


def filed_stores(conn: Connection) -> list[Filed]:
    """Most purchases first. A store with two categories is no example of either."""
    shops = shop_names(conn)
    rows = conn.execute(
        "select t.norm_description, c.name, case when t.amount_cents > 0 then 'in' else 'out' end,"
        " coalesce(t.category_source, '') = 'model', count(*)"
        " from txn t join category c on c.id = t.category_id"
        " where t.superseded_by is null and t.transfer_pair_id is null group by 1, 2, 3, 4"
    ).fetchall()
    by_store: defaultdict[str, list[tuple[str, str, bool, int]]] = defaultdict(list)
    for description, category, way, guessed, count in rows:
        by_store[shop_of(shops, description)].append((category, way, guessed, count))
    found = [
        Filed(
            store,
            given[0][0],
            sum(count for *_, count in given),
            tuple(sorted({way for _, way, _, _ in given})),
            any(guessed for _, _, guessed, _ in given),
        )
        for store, given in by_store.items()
        if len({category for category, *_ in given}) == 1
    ]
    return sorted(found, key=lambda filed: (-filed.transactions, filed.store))


def rejected(conn: Connection) -> dict[str, set[str]]:
    """Each description -> the categories that somebody has rejected for it."""
    found: defaultdict[str, set[str]] = defaultdict(set)
    for description, category in conn.execute(
        "select distinct t.norm_description, c.name from category_suggestion s"
        " join txn t on t.id = s.txn_id join category c on c.id = s.category_id"
        " where s.status = 'rejected'"
    ).fetchall():
        found[description].add(category)
    return dict(found)


def refused_for(store: OpenStore, by_description: Mapping[str, Collection[str]]) -> set[str]:
    return {name for text in store.descriptions for name in by_description.get(text, ())}


def _words(store: str) -> set[str]:
    return set(_WORD.findall(store.casefold()))


def choose(stores: Sequence[str], filed: Sequence[Filed]) -> list[Filed]:
    """Which filed stores to show with these. First some for each category, so that the model sees
    what the household means by it. Then those with a word in common, last because they are the
    most like what is asked. `filed` has the ones with most purchases first."""
    asked = set(stores)
    known = [one for one in filed if one.store not in asked]
    words = {one.store: _words(one.store) for one in known}
    # A word that many stores have, such as the name of a town, says little about any of them.
    common = Counter(word for found in words.values() for word in found)
    alike: dict[str, Filed] = {}
    for store in stores:
        mine = _words(store)
        scores = [(sum(1 / common[w] for w in mine & words[one.store]), one) for one in known]
        best = sorted((pair for pair in scores if pair[0] > 0), key=lambda pair: -pair[0])
        alike |= {one.store: one for _, one in best[:ALIKE]}
    # The best match for each store always fits: a batch is 10, so there are 20 of these at most.
    typical: list[Filed] = []
    for turn in range(TYPICAL):
        seen: Counter[str] = Counter()
        for one in known:
            if one.store in alike:
                continue
            if seen[one.category] == turn:
                typical.append(one)
            seen[one.category] += 1
    room = max(0, MOST - len(alike))
    return [*sorted(typical[:room], key=lambda one: (one.category, one.store)), *alike.values()]
