"""Spike (issue #5): compare a generated query's result with the gold result.

A result is correct when row counts match and every gold column appears as a generated column
with the same values, ignoring order. So extra columns such as a month label are fine.

Two levels: strict compares the sign too. `loose` ignores the sign, because "how much did I
spend" can reasonably come back as -812.45 or 812.45. Both are reported. Defined before any
model run, so the bar was not moved to suit the results.
"""

from collections import Counter
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from itertools import permutations


def normalize(cell: object, loose: bool) -> str:
    if cell is None:
        return "null"
    if isinstance(cell, bool):
        return str(cell).lower()
    if isinstance(cell, int | float | Decimal):
        number = Decimal(str(cell)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return str(abs(number) if loose else number)
    if isinstance(cell, datetime | date):
        return cell.isoformat()
    return str(cell).strip().lower()


def columns(rows: list[tuple[object, ...]], loose: bool) -> list[Counter[str]]:
    if not rows:
        return []
    return [Counter(normalize(row[i], loose) for row in rows) for i in range(len(rows[0]))]


def matches(
    gold: list[tuple[object, ...]], generated: list[tuple[object, ...]], loose: bool = False
) -> bool:
    if len(gold) != len(generated):
        return False
    gold_columns = columns(gold, loose)
    generated_columns = columns(generated, loose)
    if len(generated_columns) < len(gold_columns):
        return False
    # Each gold column must match a different generated column.
    return any(
        all(g == c for g, c in zip(gold_columns, chosen, strict=True))
        for chosen in permutations(generated_columns, len(gold_columns))
    )
