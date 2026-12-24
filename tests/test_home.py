"""The finance pack's Home screen: what it says, and what it does when it can't tell."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from household_finance.demo import load_demo
from household_finance.generator.household import DEFAULT_SEED, build_clean
from household_finance.home import BY_MONTH, THIS_MONTH, UNFILED, HomeScreen
from household_finance.reading import FinanceReader, Vocabulary
from household_finance.spend import build_pack

from redoubt.ask import Caller
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.screens import open_rows, open_screen
from redoubt.surface import Figure, Listing, QueueLink, ScreenView
from redoubt.tools import Table, ToolResult

TODAY = date(2026, 12, 23)
CALLER = Caller(uuid4(), "owner", "web", uuid4())


def unused(_: str) -> ToolResult:
    raise AssertionError("this test runs no SQL")


def home(categories: tuple[str, ...] = ("Groceries", "Income", "Travel")) -> HomeScreen:
    vocab = Vocabulary.from_names(["LOBLAWS"], list(categories), ["Visa"], ["Card payments"])
    return HomeScreen(FinanceReader(vocab, TODAY, unused), TODAY, unused)


def rows(*pairs: tuple[str | None, str]) -> ToolResult:
    return ToolResult(data={}, row_count=len(pairs), table=Table(("name", "total"), pairs))


MONTHS = rows(
    ("2026-08", "50.00"),  # the first month there is: it may have begun part way through
    ("2026-09", "1000.00"),
    ("2026-10", "1100.00"),
    ("2026-11", "1500.00"),
    ("2026-12", "900.00"),
)
CATEGORIES = rows((None, "80.00"), ("Groceries", "720.00"), ("Travel", "250.50"))


NONE_LEFT = rows()  # no purchase is without a category


def drawn(
    by_month: ToolResult | None,
    by_category: ToolResult | None,
    unfiled: ToolResult | None = NONE_LEFT,
) -> ScreenView:
    return home().draw({BY_MONTH: by_month, THIS_MONTH: by_category, UNFILED: unfiled})


def lines(view: ScreenView) -> dict[str, str]:
    (parts,) = [b for b in view.blocks if isinstance(b, Listing)]
    return {row.label: row.value for row in parts.rows}


def figures(view: ScreenView) -> dict[str, tuple[str, str]]:
    return {b.label: (b.value, b.note) for b in view.blocks if isinstance(b, Figure)}


def test_a_usual_month_leaves_out_this_one_and_the_first_one() -> None:
    view = drawn(MONTHS, CATEGORIES)
    assert figures(view) == {
        "December so far": ("$900.00", "As of December 23"),
        "A usual month": ("$1,200.00", "The average, September 2026 to November 2026"),
        "November 2026": ("$1,500.00", "$300.00 over a usual month"),
    }
    assert view.headline == "You've spent $900.00 so far in December"
    # Part of a month is never set against a whole one.
    assert "can't be compared yet" in view.summary


def test_a_month_with_no_rows_between_two_others_counts_as_nothing_spent() -> None:
    gap = rows(*(("2026-07", "10"), ("2026-08", "300"), ("2026-11", "300"), ("2026-12", "5")))
    # August to November is four months, two of them with nothing: 600 / 4.
    assert figures(drawn(gap, CATEGORIES))["A usual month"][0] == "$150.00"


def test_too_little_history_gives_no_usual_month() -> None:
    view = drawn(rows(("2026-10", "5"), ("2026-11", "7"), ("2026-12", "9")), CATEGORIES)
    assert list(figures(view)) == ["December so far"]
    assert "needs 3 full months" in view.summary


def test_what_has_no_category_is_its_own_line_and_leads_to_review() -> None:
    view = drawn(MONTHS, CATEGORIES)
    (parts,) = [b for b in view.blocks if isinstance(b, Listing)]
    assert [(row.label, row.value) for row in parts.rows] == [
        ("Groceries", "$720.00"),
        ("Travel", "$250.50"),
        ("No category yet", "$80.00"),
    ]
    assert parts.note == "$1,050.50 in all"
    (link,) = [b for b in view.blocks if isinstance(b, QueueLink)]
    assert "$80.00" in link.note and link.show == 3
    # Other months may still have some. The page leaves the link out when the queue is empty.
    sorted_out = drawn(MONTHS, rows(("Groceries", "800.00")))
    (link,) = [b for b in sorted_out.blocks if isinstance(b, QueueLink)]
    assert "$" not in link.note


def test_what_the_figures_leave_out_is_said() -> None:
    limits = " ".join(drawn(MONTHS, CATEGORIES).limits)
    assert "Travel is left out" in limits
    assert "December has $250.50 of it. It is in the list of categories." in limits
    assert "Card payments" in limits
    # A household with no such category has nothing to leave out.
    plain = home(("Groceries",))
    assert plain.uneven == []
    answers = {BY_MONTH: MONTHS, THIS_MONTH: None, UNFILED: None}
    assert "Travel" not in " ".join(plain.draw(answers).limits)


def test_it_points_to_travel_in_the_list_only_when_it_is_there() -> None:
    def said(by_category: ToolResult | None, unfiled: ToolResult = NONE_LEFT) -> str:
        return drawn(MONTHS, by_category, unfiled).limits[0]

    groceries = rows(("Groceries", "800.00"))
    assert said(groceries).endswith("else. December has none filed so far.")
    # Only suggested, so nothing is filed. It has a line all the same.
    assert said(groceries, rows(("Travel", "35.00"))).endswith("It is in the list of categories.")
    # The categories could not be added up, so there is no list, and nothing to say of December.
    assert said(None).endswith("hide everything else.")


def test_a_category_is_a_range_while_something_could_join_it() -> None:
    # $60 is suggested for groceries, and nothing is suggested for the other $20.
    view = drawn(MONTHS, CATEGORIES, rows((None, "20.00"), ("Groceries", "60.00")))
    assert lines(view) == {
        "Groceries": "$720.00 to $800.00",
        "Travel": "$250.50 to $270.50",
        "No category yet": "$80.00",
    }
    assert "A range starts at what is filed" in " ".join(view.limits)
    # Everything left is suggested for groceries, so nothing could join Travel.
    view = drawn(MONTHS, CATEGORIES, rows(("Groceries", "80.00")))
    assert lines(view)["Travel"] == "$250.50"
    # The last one is filed.
    view = drawn(MONTHS, rows(("Groceries", "800.00"), ("Travel", "250.50")))
    assert lines(view) == {"Groceries": "$800.00", "Travel": "$250.50"}
    assert "range" not in " ".join(view.limits)


def test_only_a_category_that_counts_gets_a_line_for_what_is_suggested() -> None:
    found = rows(("Card payments", "40.00"), ("Income", "5.00"), ("Travel", "35.00"))
    assert lines(drawn(MONTHS, rows((None, "80.00")), found)) == {
        "No category yet": "$80.00",
        "Travel": "$0.00 to $35.00",
    }


def test_a_category_is_not_shown_as_settled_when_that_is_not_known() -> None:
    assert lines(drawn(MONTHS, CATEGORIES, None))["Travel"] == "$250.50 or more"


def test_no_answer_is_never_shown_as_a_number() -> None:
    view = drawn(None, None)
    assert view.headline == "Can't tell how December is going"
    assert figures(view) == {"Where it went in December": ("Can't tell", "")}
    assert "$" not in view.headline + view.summary


def test_an_empty_household_is_told_what_to_do() -> None:
    view = drawn(rows(), rows())
    assert view.headline == "Nothing to show yet" and list(view.blocks) == []


# --- against Postgres ---


@pytest.fixture
def screen(built_settings: DbSettings) -> HomeScreen:
    with built_settings.connect(APP_ROLE) as conn:
        load_demo(conn, build_clean(DEFAULT_SEED, TODAY))
    surface = build_pack(built_settings, today=lambda: TODAY).surface
    assert surface is not None
    found = surface.screens[0]
    assert isinstance(found, HomeScreen)
    return found


def test_every_number_adds_up_from_the_rows_behind_it(screen: HomeScreen, tmp_path: Path) -> None:
    shown = open_screen(screen, "household_finance", tmp_path, caller=CALLER)
    assert shown["error"] is None and [q["error"] for q in shown["questions"]] == [None, None, None]
    by_label = {b["label"]: b for b in shown["view"]["blocks"] if "label" in b}
    listing = by_label["Where it went in December"]

    def behind(question: str) -> list[list[str | None]]:
        found = open_rows(screen, "household_finance", question, tmp_path, caller=CALLER)
        assert found is not None and found["error"] is None and not found["truncated"]
        assert found["table"]["columns"][0] == "posted_on"
        return found["table"]["rows"]

    counted = behind(THIS_MONTH)
    total = sum((Decimal(row[-1] or 0) for row in counted), Decimal(0))
    assert listing["note"] == f"${total:,.2f} in all"
    december = [
        Decimal(row[-1] or 0) for row in behind(BY_MONTH) if (row[0] or "").startswith("2026-12")
    ]
    assert by_label["December so far"]["value"] == f"${sum(december):,.2f}"
    assert "Travel" not in {row[2] for row in behind(BY_MONTH)}
