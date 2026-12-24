"""How often a store's other purchases suggest the right category for a new spelling (#144).

The names are the ones kept back for the categories eval, so the grouping was not written around
them. The first set of spellings comes from the generator, which the grouping was written around.
The second was written for this measurement, before it was first run, and has forms the generator
never makes. docs/evals.md has the numbers. No database: this is the choice, not the job.
"""

import random
from collections import Counter
from collections.abc import Callable

from household_finance.generator.heldout import HELDOUT_MERCHANTS
from household_finance.generator.household import _noisy  # pyright: ignore[reportPrivateUsage]
from household_finance.importer import normalize
from household_finance.kinds import settled_shops, shop_of
from household_finance.stores import group_stores, store_name

SEEDS = range(1000, 1030)
FILED, NEW = 8, 3  # purchases at each store
TOWNS = ("HALIFAX NS", "TORONTO ON", "DARTMOUTH NS")
Spell = Callable[[random.Random, str], str]


def other_forms(rng: random.Random, name: str) -> str:
    squashed = name.replace(" ", "")
    forms = (
        f"TST* {name}",
        f"PAYPAL *{squashed[:12]}",
        f"{name} {rng.randint(1, 999):04d} {rng.choice(TOWNS)}",
        f"{squashed}.COM",
        f"PREAUTHORIZED DEBIT {name}",
        f"{name}-{rng.randint(1000, 9999)}",
        name[:12].strip(),
        f"{name} INC",
        f"VISA DEBIT {name} CA",
        f"{name} {rng.choice(TOWNS)}",
    )
    return rng.choice(forms)


def measured(spell: Spell) -> Counter[str]:
    """Over 30 households: file 8 purchases at each store, then look at the spellings that are new
    among 3 more."""
    numbers = {name: n for n, name in enumerate(sorted({m.category for m in HELDOUT_MERCHANTS}))}
    counted: Counter[str] = Counter()
    for seed in SEEDS:
        rng = random.Random(f"{seed}/144")

        def bought(times: int, rng: random.Random = rng) -> list[tuple[str, int]]:
            return [
                (normalize(spell(rng, store.name)), numbers[store.category])
                for store in HELDOUT_MERCHANTS
                for _ in range(times)
            ]

        filed = bought(FILED)
        known = {description for description, _ in filed}
        new = [row for row in bought(NEW) if row[0] not in known]
        groups = group_stores([description for description, _ in filed + new]).spellings
        shops = {store_name(way): store.upper() for store, ways in groups.items() for way in ways}
        settled = settled_shops(shops, filed)
        for description, category in new:
            found = settled.get(shop_of(shops, description))
            counted["none" if found is None else "right" if found == category else "wrong"] += 1
    return counted


def test_a_new_spelling_the_grouping_knows_gets_its_stores_category() -> None:
    counted = measured(_noisy)
    assert counted["wrong"] == 0
    assert counted["right"] / counted.total() > 0.95


def test_a_new_kind_of_spelling_gets_nothing_rather_than_a_wrong_category() -> None:
    counted = measured(other_forms)
    assert counted["wrong"] == 0
    assert 0.5 < counted["right"] / counted.total() < 0.65  # if this rises, update docs/evals.md


def test_a_store_filed_two_ways_settles_nothing() -> None:
    shops = {"corner bakery": "CORNER BAKERY", "bakery corner": "CORNER BAKERY"}
    assert settled_shops(shops, [("CORNER BAKERY", 1), ("BAKERY CORNER", 1)]) == {
        "CORNER BAKERY": 1
    }
    assert settled_shops(shops, [("CORNER BAKERY", 1), ("BAKERY CORNER", 2)]) == {}
