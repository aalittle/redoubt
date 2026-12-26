"""The page of trips and projects: what each came to, in which categories, and its purchases."""

from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import date
from decimal import Decimal
from hashlib import sha256

from household_finance.home import CANT_TELL, money
from household_finance.reading import FinanceReader, FinanceReading
from household_finance.trips import TAKE_OUT
from redoubt.reading import Reading, ReadingField, ReadingUnavailable
from redoubt.surface import Answers, Listing, Question, Row, RowAction, ScreenView
from redoubt.tools import ToolResult

TRIPS, BY_CATEGORY, COUNTS = "trips", "trips_by_category", "trips_counted"
SHOWN = 4  # categories named under a trip


def trip_question(name: str) -> str:
    return f"trip_{sha256(name.encode()).hexdigest()[:16]}"


def _day(iso: str) -> str:
    day = date.fromisoformat(iso)
    return f"{day:%B} {day.day}, {day.year}"


class TripsScreen:
    name = "trips"
    title = "Trips and projects"

    def __init__(self, reader: FinanceReader, rows: Callable[[str], ToolResult]) -> None:
        self.reader = reader
        self._rows = rows

    def questions(self) -> Sequence[Question]:
        if self.reader.unavailable is not None:
            raise ReadingUnavailable(self.reader.unavailable)
        by_category = (
            "SELECT trip, category, SUM(spend) AS total FROM ask.transactions"
            " WHERE trip IS NOT NULL GROUP BY 1, 2 HAVING SUM(spend) <> 0 ORDER BY 1, 2"
        )
        counts = (
            "SELECT trip, COUNT(DISTINCT id) FILTER (WHERE spend <> 0) AS purchases,"
            " COUNT(DISTINCT id) AS in_all FROM ask.transactions"
            " WHERE trip IS NOT NULL GROUP BY 1 ORDER BY 1"
        )
        return [
            _fixed(
                TRIPS,
                "Your trips and projects",
                "SELECT name, first_day, last_day FROM ask.trips ORDER BY first_day DESC, name",
                "their names and days",
            ),
            _fixed(BY_CATEGORY, "What each came to, by category", by_category, "spending"),
            _fixed(COUNTS, "How many purchases are in each", counts, "purchases"),
        ]

    def run(self, sql: str) -> ToolResult:
        return self._rows(sql)

    def rows(self, sql: str) -> ToolResult:
        return self._rows(sql)

    def find(self, question_id: str) -> Question | None:
        names = self.reader.vocab.trips
        return next((self._behind(n) for n in names if trip_question(n) == question_id), None)

    def _behind(self, name: str) -> Question:
        reading = FinanceReading(trips=[name])
        return Question(
            trip_question(name),
            name,
            self.reader.stated(reading),
            self.reader.rows_sql(reading),
            RowAction("Take out", TAKE_OUT, "id", {"trip": name}),
        )

    def draw(self, answers: Answers) -> ScreenView:
        trips, sums, counted = (answers[name] for name in (TRIPS, BY_CATEGORY, COUNTS))
        if any(one is None or one.table is None or one.truncated for one in (trips, sums, counted)):
            return ScreenView(f"{CANT_TELL} what your trips came to", "Try again.", ())
        assert trips and trips.table and sums and sums.table and counted and counted.table
        if not trips.table.rows:
            return ScreenView(
                "No trips or projects yet",
                "Name one under Teach me something, on the page What you taught me. Then put"
                " purchases in it, and ask what it cost.",
                (),
            )
        parts: defaultdict[str, list[tuple[str, Decimal]]] = defaultdict(list)
        for trip, category, amount in sums.table.rows:
            parts[str(trip)].append((category or "no category yet", Decimal(amount or 0)))
        many = {str(trip): int(count or 0) for trip, count, _ in counted.table.rows}
        in_all = {str(trip): int(count or 0) for trip, _, count in counted.table.rows}
        rows: list[Row] = []
        for name, first, last in trips.table.rows:
            name = str(name)
            of_it = sorted(parts[name], key=lambda part: (-part[1], part[0]))
            amount = sum((part[1] for part in of_it), Decimal(0))
            said = [f"{_day(str(first))} to {_day(str(last))}."]
            if count := many.get(name, 0):
                shown = ", ".join(f"{what} {money(size)}" for what, size in of_it[:SHOWN])
                more = len(of_it) - SHOWN
                shown += f", and {more} more" if more > 0 else ""
                said.append(f"{count} purchase{'s' if count > 1 else ''}: {shown}.")
            if aside := in_all.get(name, 0) - count:
                said.append(f"{aside} in it that no total counts, such as one you left out.")
            elif not count:
                said.append("Nothing is in it yet.")
            known = name in self.reader.vocab.trips
            rows.append(
                Row(
                    name,
                    max(amount, Decimal(0)),
                    money(amount),
                    question=trip_question(name) if known and count else None,
                    details=said,
                )
            )
        behind = [self._behind(row.label) for row in rows if row.question is not None]
        note = "A purchase in one keeps its category, so it is in that total too."
        return ScreenView(
            self.title,
            "What you said belongs together, whatever the category.",
            [Listing("What each came to", rows, BY_CATEGORY, note)],
            (
                "Only purchases that you put in a trip are counted. One bought on those days and"
                " not put in is not.",
            ),
            behind,
        )


def _fixed(name: str, label: str, sql: str, measure: str) -> Question:
    fields = (
        ReadingField("measure", measure, "fixed"),
        ReadingField("trips", "all", "fixed"),
        ReadingField("months", "all dates", "fixed"),
    )
    return Question(name, label, Reading(fields, sql))
