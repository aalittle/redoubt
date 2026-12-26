"""The headings that a long list of categories is chosen from: which one each name is under, and
moving one by hand."""

from typing import Any

import pytest
from household_finance.kinds import KINDS, SetCategorySection
from household_finance.screens import SURFACE, SectionForm
from household_finance.sections import OTHER, SECTIONS, SHORT, guessed, in_sections, known, sections
from test_categorize import World
from test_categorize import world as old_world  # noqa: F401 -- a fixture is used by name

from redoubt.db.settings import DbSettings

LONG = [
    "Account transfers", "Bank fees", "Car insurance", "Card payments", "Coffee", "Dental",
    "Electricity", "Gas", "Groceries", "Kids clothing", "Miscellaneous", "Pets", "Rent", "Travel",
]  # fmt: skip


@pytest.mark.parametrize(
    ("category", "section"),
    [
        ("Car insurance", "Car"),
        ("Health insurance", "Health"),
        ("Insurance", "Banking"),
        ("Gas", "Car"),
        ("Gas & electricity", "Utilities"),
        ("Clothing", "Shopping"),
        ("Kids clothing", "Children"),
        ("Property tax", "Home"),
        ("Tax refund", "Income & tax"),
        ("Income", "Income & tax"),
        ("Card payments", "Banking"),
        ("Car repairs", "Car"),
        ("Home repairs", "Home"),
        ("Work - Sam", "Work"),
        ("Beer, wine and liquor", "Food & drink"),
        # Whole words only: these hold "car", "pet" and "bar".
        ("Carpets", OTHER),
        ("Barbers", OTHER),
        ("Something new", OTHER),
        ("", OTHER),
    ],
)
def test_a_name_points_to_its_section(category: str, section: str) -> None:
    assert guessed(category) == section and section in SECTIONS


def test_every_category_is_listed_once_and_other_comes_last() -> None:
    found = in_sections(LONG, {})
    assert sorted(name for part in found for name in part.options) == sorted(LONG)
    labels = [part.label for part in found]
    assert labels == [*sorted(labels[:-1]), OTHER]
    assert all(list(part.options) == sorted(part.options) for part in found)


def test_a_short_list_has_no_headings_until_someone_arranges_it() -> None:
    few = LONG[:SHORT]
    assert in_sections(few, {}) == []
    (first,) = [part for part in in_sections(few, {"Coffee": "Out"}) if part.label == "Out"]
    assert first.options == ["Coffee"]


@pytest.fixture
def world(old_world: World) -> World:  # noqa: F811
    # One row for each: a proposal that changes more than it said is refused.
    assert old_world.apply("add_category", {"names": LONG}, len(LONG)) == "applied"
    return old_world


def test_moving_one_changes_where_it_is_listed_and_no_total(
    world: World, built_settings: DbSettings
) -> None:
    def under() -> dict[str, str]:
        found = sections(world.conn, LONG)
        return {name: part.label for part in found for name in part.options}

    def spent() -> list[tuple[Any, ...]]:
        with built_settings.connect("redoubt_ask") as conn:
            return conn.execute(b"select sum(spend) from ask.transactions").fetchall()

    before, total = under(), spent()
    draft = SectionForm().draft(world.conn, {"category": "Coffee", "section": "Other", "new": ""})
    describe = KINDS[draft.kind].describe
    assert describe is not None
    card = dict(describe(world.conn, SetCategorySection.model_validate(draft.payload)))
    assert card["Now under"] == "Food & drink" and "no total changes" in card["Effect"]
    assert under() == before  # nothing is changed by asking
    assert world.apply(draft.kind, dict(draft.payload)) == "applied"
    assert under() == {**before, "Coffee": "Other"} and spent() == total
    assert "already under" in world.apply(draft.kind, dict(draft.payload))


def test_a_new_section_can_be_named_and_is_then_one_to_choose(world: World) -> None:
    form = SectionForm()
    values = {"category": "Pets", "section": "Car", "new": "  Our   dog "}
    draft = form.draft(world.conn, values)
    assert world.apply(draft.kind, dict(draft.payload)) == "applied"
    assert "Our dog" in known(world.conn) and known(world.conn)[-1] == OTHER
    # One that is there already is used as it is written.
    again = form.draft(world.conn, {"category": "Dental", "section": "Car", "new": "our DOG"})
    assert again.payload == {"category": "Dental", "section": "Our dog"}
    assert "no category" in world.apply(draft.kind, {"category": "Nope", "section": "Car"})


def test_every_picker_offers_the_same_sections(world: World) -> None:
    queue = SURFACE.queue
    assert queue is not None
    view = queue.view(world.conn)
    named = [field for form in SURFACE.forms for field in form.fields(world.conn)]
    pickers = [field for field in named if field.name == "category"]
    assert len(pickers) == 4
    for options, found in [
        (view.choices, view.sections),
        *((field.options, field.sections) for field in pickers),
    ]:
        assert found and sorted(o for part in found for o in part.options) == sorted(options)


def test_a_section_needs_a_name() -> None:
    with pytest.raises(ValueError):
        SetCategorySection.model_validate({"category": "Pets", "section": "  "})
