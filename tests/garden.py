"""A pack's screen that has nothing to do with money, for the tests of the harness's side."""

from collections.abc import Mapping, Sequence
from decimal import Decimal

from redoubt.reading import Reading, ReadingField
from redoubt.surface import (
    Answers,
    Figure,
    Listing,
    Point,
    Question,
    QueueLink,
    Row,
    ScreenView,
    Series,
)
from redoubt.tools import Table, ToolError, ToolResult


def question(name: str, label: str) -> Question:
    fields = (ReadingField("measure", name, "default"),)
    reading = Reading(fields, f"SELECT {name} FROM beds")
    return Question(name, label, reading, f"SELECT bed, {name} FROM beds")


class GardenScreen:
    """How the garden is doing. Its questions have fixed readings, like any screen's."""

    name = "garden"
    title = "The garden"

    def __init__(self, results: Mapping[str, ToolResult] | None = None) -> None:
        self.results = ANSWERS if results is None else results
        self.ran: list[str] = []

    def questions(self) -> Sequence[Question]:
        return [question("water", "Water this week"), question("plants", "Plants in each bed")]

    def run(self, sql: str) -> ToolResult:
        self.ran.append(sql)
        name = sql.removeprefix("SELECT ").removesuffix(" FROM beds")
        if name not in self.results:
            raise ToolError("the query took too long")
        return self.results[name]

    def rows(self, sql: str) -> ToolResult:
        self.ran.append(sql)
        return result(("North", "bean"), ("South", "leek"))

    def draw(self, answers: Answers) -> ScreenView:
        water, plants = answers["water"], answers["plants"]
        litres = None if water is None or water.table is None else water.table.rows[0][0]
        beds = () if plants is None or plants.table is None else plants.table.rows
        return ScreenView(
            headline="Two beds are dry",
            summary="The rain on Tuesday reached the others.",
            blocks=[
                Figure("Water", "can't tell" if litres is None else f"{litres} L", "water"),
                Series(
                    "By day",
                    [
                        Point("Mon", Decimal("2.5"), "2.5 L"),
                        Point("Tue", Decimal(1), "1 L", unfinished=True),
                    ],
                    "water",
                ),
                Listing(
                    "Beds",
                    [Row(str(bed), Decimal(str(n)), f"{n} plants") for bed, n in beds],
                    "plants",
                ),
                QueueLink("Name 3 seedlings"),
            ],
            limits=["Pots are not counted."],
        )


def result(*rows: tuple[str, ...]) -> ToolResult:
    columns = tuple(f"c{n}" for n in range(len(rows[0])))
    return ToolResult(data={}, summary="", row_count=len(rows), table=Table(columns, rows))


ANSWERS: dict[str, ToolResult] = {
    "water": result(("3.5",)),
    "plants": result(("North", "4"), ("South", "11")),
}
