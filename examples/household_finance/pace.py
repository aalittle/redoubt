"""A month day by day beside the months before it, and where it could finish.

The finish is not a prediction of one number. It is this month so far, plus the least and the most
that any past month added after the same day. Nothing is fitted, so a person can check it by hand.
"""

from calendar import monthrange
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

FOR_FINISH = 6  # full months before a finish is given. With fewer, the range misses too often


@dataclass(frozen=True)
class Pace:
    """Each list has the total by the end of each day, the first of the month first."""

    so_far: Sequence[Decimal]  # to the last day with anything counted
    usual: Sequence[Decimal]  # the average of the past months, for the whole month
    lowest: Sequence[Decimal]
    highest: Sequence[Decimal]
    finish: tuple[Decimal, Decimal] | None  # the low and high end
    held: int  # of the past months, how many finished inside a range worked out the same way
    tried: int


def running(days: Mapping[int, Decimal], length: int) -> list[Decimal]:
    """The total by the end of each day, in a month of `length` days. What a longer month had after
    that counts on the last day, so the last total is always the whole month's."""
    found: list[Decimal] = []
    total = Decimal(0)
    for day in range(1, length):
        total += days.get(day, Decimal(0))
        found.append(total)
    return [*found, sum(days.values(), Decimal(0))]


def finish(
    so_far: Decimal, day: int, past: Sequence[Sequence[Decimal]]
) -> tuple[Decimal, Decimal] | None:
    if len(past) < FOR_FINISH:
        return None
    added = [month[-1] - month[day - 1] for month in past]
    return so_far + min(added), so_far + max(added)


def replayed(day: int, past: Sequence[Sequence[Decimal]]) -> tuple[int, int]:
    """(held, tried): the same range for each past month, from only the months before it. Not from
    all the others: the lowest and highest of them would then always miss, and no other ever."""
    held = tried = 0
    for at, month in enumerate(past):
        found = finish(month[day - 1], day, past[:at])
        if found is not None:
            tried += 1
            held += found[0] <= month[-1] <= found[1]
    return held, tried


def pace(month: str, by_day: Mapping[str, Decimal], full: Sequence[str]) -> Pace | None:
    """`by_day` is {"2026-12-05": what was counted that day}. `full` is the past months to compare
    with, oldest first. None if there is nothing this month, or nothing to compare it with."""
    days: dict[str, dict[int, Decimal]] = {}
    for when, total in by_day.items():
        days.setdefault(when[:7], {})[int(when[8:10])] = total
    if month not in days or not full:
        return None
    length = monthrange(int(month[:4]), int(month[5:]))[1]
    past = [running(days.get(one, {}), length) for one in full]
    # The last day with anything on it, not today: the newest file may have ended before today, and
    # a flat line up to today would say that nothing was bought.
    day = max(days[month])
    so_far = running(days[month], length)[:day]
    held, tried = replayed(day, past)
    return Pace(
        so_far=so_far,
        usual=[sum(on, Decimal(0)) / len(past) for on in zip(*past, strict=True)],
        lowest=[min(on) for on in zip(*past, strict=True)],
        highest=[max(on) for on in zip(*past, strict=True)],
        finish=finish(so_far[-1], day, past) if day < length else None,
        held=held,
        tried=tried,
    )
