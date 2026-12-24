"""A month day by day, and how often the range for its finish comes true."""

from collections import defaultdict
from datetime import date
from decimal import Decimal

from household_finance.generator.household import build_clean
from household_finance.pace import FOR_FINISH, finish, pace, replayed, running


def amounts(*values: int) -> list[Decimal]:
    return [Decimal(value) for value in values]


def test_the_last_day_is_always_the_whole_month() -> None:
    days = {2: Decimal(10), 31: Decimal(5)}
    assert running(days, 31)[-1] == 15 and running(days, 31)[29] == 10
    # In February, what January had on the 31st counts on the 28th.
    assert len(running(days, 28)) == 28 and running(days, 28)[-1] == 15


def test_the_finish_adds_the_least_and_the_most_of_past_months() -> None:
    past = [amounts(100, 100 + more) for more in (50, 20, 70, 30, 40, 60)]
    assert finish(Decimal(500), 1, past) == (520, 570)
    assert finish(Decimal(500), 1, past[: FOR_FINISH - 1]) is None
    # A month where money came back later can end lower than it is now.
    assert finish(Decimal(500), 1, [*past, amounts(100, 90)]) == (490, 570)


def test_a_past_month_is_replayed_from_only_the_months_before_it() -> None:
    added = (50, 20, 70, 30, 40, 60, 45, 90)  # the seventh is inside the first six, the last not
    assert replayed(1, [amounts(0, more) for more in added]) == (1, 2)
    assert replayed(1, [amounts(0, more) for more in added[:6]]) == (0, 0)


def test_there_is_no_pace_without_a_month_to_compare_or_a_day_this_month() -> None:
    by_day = {"2026-12-05": Decimal(5)}
    assert pace("2026-12", by_day, []) is None
    assert pace("2026-12", {"2026-11-05": Decimal(5)}, ["2026-11"]) is None
    over = pace("2026-12", {**by_day, "2026-12-31": Decimal(1)}, ["2026-11"])
    assert over is not None and over.finish is None and len(over.so_far) == 31


def test_the_range_comes_true_about_as_often_as_it_should() -> None:
    """docs/evals.md has these numbers. With eleven months before, a twelfth like them falls inside
    their lowest and highest 10 times in 12."""
    held = {(months, day): 0 for months in (6, 11) for day in (5, 10, 15, 20, 25)}
    for seed in range(300):
        found: defaultdict[str, defaultdict[int, Decimal]] = defaultdict(
            lambda: defaultdict(Decimal)
        )
        # The month that is left out of the comparison is the last full one, so that it has none of
        # the rows that a generated household only has near its last day.
        for row in build_clean(seed, date(2027, 1, 31)):
            if row.category is not None and row.category not in ("Income", "Travel"):
                found[f"{row.posted_on:%Y-%m}"][row.posted_on.day] -= Decimal(row.amount_cents)
        *past, month = [running(found[name], 31) for name in sorted(found)[:-1]]
        for months, day in held:
            ends = finish(month[day - 1], day, past[-months:])
            assert ends is not None
            held[months, day] += ends[0] <= month[-1] <= ends[1]
    assert all(count >= 300 * 0.80 for (months, _), count in held.items() if months == 11), held
    assert all(count >= 300 * 0.65 for (months, _), count in held.items() if months == 6), held
