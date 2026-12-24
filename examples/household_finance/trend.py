"""Whether a year of monthly totals changed by more than chance.

Monthly spending jumps about. Compare any two halves of a year and one is higher, so "dining is up"
is nearly always true and nearly always means nothing. This says so only when the gap between the
halves is large beside the usual month-to-month spread.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from math import inf, sqrt
from statistics import mean

# Measured on 300 made-up households with no change in them (tests/test_year.py, docs/evals.md).
# At 3 it named one in 38 of them. At 4, in 7. Higher misses more real changes.
BAR = 4.0  # standard errors
MOST, LEAST = 12, 10  # full months compared. Two equal halves, so an even number


@dataclass(frozen=True)
class Change:
    before: Decimal  # the average month in the first half
    after: Decimal
    errors: float  # how many standard errors apart

    @property
    def real(self) -> bool:
        return self.errors >= BAR


def compared(months: Sequence[str]) -> Sequence[str]:
    """The last full months that are compared, or none if there are too few."""
    size = min(len(months), MOST) // 2 * 2
    return months[-size:] if size >= LEAST else ()


def change(totals: Sequence[Decimal]) -> Change:
    """The second half against the first. The spread is taken inside each half: over the whole
    year, a real change would widen the spread it is measured against, and hide itself."""
    if len(totals) < 4 or len(totals) % 2:
        raise ValueError("two halves of at least two months are compared")
    half = len(totals) // 2
    first, second = totals[:half], totals[half:]
    before, after = mean(first), mean(second)
    squares = sum((x - before) ** 2 for x in first) + sum((x - after) ** 2 for x in second)
    error = sqrt(float(squares) / (len(totals) - 2) * 2 / half)
    gap = abs(float(after - before))
    return Change(before, after, gap / error if error else (inf if gap else 0.0))
