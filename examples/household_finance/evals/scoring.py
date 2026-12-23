"""When an answer to a spending question is right. Written and committed before the run it scores.

The rules are the ones PRD metric 2 sets, and issue #66 used:

- **A number matches gold** to the cent, ignoring its sign, with rows in any order. Each gold row
  must be a row of the answer: the same values, in columns that may be in another order. Extra
  columns, such as a month's name, are fine. Text matches without case, and store names by their
  letters alone.
- **The first answer** is the question as typed. It is correct, wrong (rows that don't match gold),
  declined (no SQL), or failed (the SQL gave an error, so no number was shown).
- **The reading equals the gold reading** when every field below does. A gold kind of "outside"
  equals nothing. Lists are compared as sets, without case. `n` counts only for top_n, and
  `group_by` only for the kinds that group.
- **Silently wrong:** a wrong first answer whose reading equals gold.
- **One correction:** if the first answer is not correct and the reading differs from gold in
  exactly one field, that field is set to its gold value and the question asked again.
"""

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from itertools import permutations
from typing import Any

from household_finance.reading import BY_PERIOD, GROUPED, FinanceReading, Vocabulary
from household_finance.stores import store_name

Rows = Sequence[Sequence[object]]
STORES = ("merchants", "excluded_merchants")
LISTS = ("categories", "accounts", "excluded_categories", *STORES)
_CENT = Decimal("0.01")


def _cell(value: object) -> str:
    text = str(value).strip()
    try:
        return str(abs(Decimal(text).quantize(_CENT, rounding=ROUND_HALF_UP)))
    except InvalidOperation:
        return text.lower()


def _letters(name: str) -> str:
    return re.sub(r"[^a-z]", "", store_name(name))


def _same_cell(gold: str, got: str) -> bool:
    if gold == got:
        return True
    ours, theirs = _letters(gold), _letters(got)
    return bool(ours) and ours == theirs


def matches(gold: Rows, rows: Rows) -> bool:
    if len(gold) != len(rows):
        return False
    if not gold:
        return True
    want = [tuple(_cell(v) for v in row) for row in gold]
    have = [tuple(_cell(v) for v in row) for row in rows]
    if len(have[0]) < len(want[0]):
        return False
    return any(
        _rows_match(want, [tuple(row[i] for i in chosen) for row in have])
        for chosen in permutations(range(len(have[0])), len(want[0]))
    )


def _rows_match(want: list[tuple[str, ...]], have: list[tuple[str, ...]]) -> bool:
    left = list(have)
    for row in want:
        found = next(
            (r for r in left if all(_same_cell(a, b) for a, b in zip(row, r, strict=True))), None
        )
        if found is None:
            return False
        left.remove(found)
    return True


def _names(field: str, values: Sequence[str] | None) -> set[str]:
    return {_letters(v) if field in STORES else v.lower() for v in values or []}


def differences(reading: FinanceReading, gold: Mapping[str, Any]) -> list[str]:
    if gold["kind"] == "outside":
        return ["kind"]
    found = [f for f in LISTS if _names(f, getattr(reading, f)) != _names(f, gold.get(f))]
    if reading.kind != gold["kind"]:
        found.append("kind")
    if reading.measure != gold["measure"]:
        found.append("measure")
    if Counter(reading.months or []) != Counter(gold["months"] or []):
        found.append("months")
    if reading.status != gold["status"]:
        found.append("status")
    least = gold["min_amount"]
    if reading.min_amount != (None if least is None else Decimal(str(least))):
        found.append("min_amount")
    if gold["kind"] == "top_n" and reading.n != gold["n"]:
        found.append("n")
    if gold["kind"] in GROUPED | BY_PERIOD and reading.group_by != gold["group_by"]:
        found.append("group_by")
    return found


def correction(field: str, gold: Mapping[str, Any], vocab: Vocabulary) -> str:
    """What the person would type to set this field to its gold value."""
    value = gold[field]
    if field in STORES and value:
        known = {_letters(store): store for store in vocab.merchants}
        value = [known.get(_letters(str(name)), str(name)) for name in value]
    if field in LISTS:
        return ",".join(value) or ("none" if field.startswith("excluded") else "any")
    empty = {"months": "all", "status": "any", "min_amount": "none"}
    if not value:
        return empty.get(field, "")
    return ",".join(value) if field == "months" else str(value)
