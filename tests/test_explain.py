"""Explain a month: what made one month differ from a usual one."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from household_finance.demo import load_demo
from household_finance.explain import (
    BY_CATEGORY,
    BY_STORE,
    EVERY_MONTH,
    HASH,
    LARGEST,
    PACKED,
    UNFILED,
    ExplainScreen,
    category_question,
    name_hash,
    usual_amounts,
)
from household_finance.generator.household import DEFAULT_SEED, build_clean
from household_finance.home import BY_MONTH
from household_finance.letter import LetterScreen
from household_finance.reading import FinanceReader, Vocabulary, months_back, with_stores
from household_finance.spend import build_pack
from household_finance.year import YearScreen
from test_year import table, unused

from redoubt.ask import Caller
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.query_isolation import MAX_SQL_CHARS, MAX_VALUE_CHARS
from redoubt.screens import open_rows, open_screen
from redoubt.surface import Choice, Differences, Figure, ScreenView, screen_json
from redoubt.tools import ToolResult

TODAY = date(2026, 12, 23)
MONTHS = months_back(TODAY, 14)
CALLER = Caller(uuid4(), "owner", "web", uuid4())
NOVEMBER = "2026-11"


def year(*categories: str, left_out: tuple[str, ...] = ()) -> YearScreen:
    names = ["LOBLAWS", "AIR NORTH 0042", "BLUE DOOR", "SQ *BLUEDOOR", "CORNER CAFE"]
    vocab = Vocabulary.from_names(names, list(categories), ["Visa"], list(left_out))
    return YearScreen(FinanceReader(vocab, TODAY, unused), TODAY, unused)


def explain(*categories: str) -> ExplainScreen:
    screen = year(*(categories or ("Dining", "Gas", "Travel"))).picked(NOVEMBER)
    assert screen is not None
    return screen


# Four full months, August to November. July is the first there is, so it is not one of them.
SUMS = {"Travel": (480, 480), "Dining": (300, 1000), "Gas": (100, 600), None: (20, 20)}
AUGUST_ON = ("2026-08", "2026-09", "2026-10")


def packed(*names: tuple[str, str, str]) -> str:
    """As the query packs them: each name's hash, the month, and all full months."""
    return f"[{', '.join(f'["{name_hash(name)}", {a}, {b}]' for name, a, b in names)}]"


def answered(**changed: ToolResult | None) -> dict[str, ToolResult | None]:
    """November came to 900. All four came to 2100: 400 in each of the other three."""
    rest = [("2026-07", "50"), *((month, "400") for month in AUGUST_ON)]
    return {
        EVERY_MONTH: table(*rest, (NOVEMBER, "900")),
        BY_MONTH: table(*rest, (NOVEMBER, "420")),
        BY_CATEGORY: table(*((name, str(a), str(b)) for name, (a, b) in SUMS.items())),
        BY_STORE: table(
            ("Travel", packed(("air north", "480.00", "480.00"))),
            ("Dining", packed(("blue door", "150.00", "150.00"), ("corner cafe", "0", "400.00"))),
            ("Dining", packed(("bluedoor", "50.00", "50.00"))),
        ),
        LARGEST: table(("Travel", "AIR NORTH 0042", "2026-11-12", "480")),
        **changed,
    }


def drawn(**changed: ToolResult | None) -> ScreenView:
    screen = explain()
    view = screen.draw(answered(**changed))
    json.dumps(screen_json(view, [*screen.questions(), *view.behind]))
    return view


def sides(view: ScreenView) -> dict[str, list[tuple[str, str]]]:
    blocks = [b for b in view.blocks if isinstance(b, Differences)]
    return {b.label: [(item.label, item.value) for item in b.items] for b in blocks}


def test_the_lines_say_what_differed_the_largest_first() -> None:
    view = drawn()
    assert view.headline == "November 2026 was $375.00 over a usual month"
    assert view.summary == (
        "Higher than 3 of the other 3 full months. The largest difference is Travel: $360.00 more."
    )
    # Both blocks draw their bars on one scale, or the smaller side would look as large.
    assert {b.top for b in view.blocks if isinstance(b, Differences)} == {Decimal(360)}
    assert sides(view) == {
        "Higher than usual": [
            ("Travel", "$360.00 more"),
            ("Dining", "$50.00 more"),
            ("No category yet", "$15.00 more"),
        ],
        "Lower than usual": [("Gas", "$50.00 less")],
    }


def test_a_line_names_its_stores_and_its_largest_purchase() -> None:
    (up, _) = [b for b in drawn().blocks if isinstance(b, Differences)]
    travel, dining, *_ = up.items
    assert travel.details == [
        "$480.00 in November 2026, and $120.00 in a usual month.",
        "The most by store: AIR NORTH $360.00 more.",
        "The largest purchase: AIR NORTH 0042, $480.00 on November 12.",
    ]
    # The cafe fell, so it is no part of why dining rose.
    assert dining.details[1:] == ["The most by store: BLUE DOOR $150.00 more."]


def test_travel_counts_here_and_the_figure_the_other_screens_show_is_beside_it() -> None:
    figures = {b.label: (b.value, b.note) for b in drawn().blocks if isinstance(b, Figure)}
    assert figures["A usual month"][0] == "$525.00"
    value, note = figures["Without Travel"]
    # (420 + 3 * 400) / 4 is 405.
    assert value == "$15.00 over usual" and "usually $405.00" in note


def test_a_month_under_a_usual_one_starts_with_what_was_lower() -> None:
    view = drawn(
        **{
            EVERY_MONTH: table(("2026-07", "5"), *((m, "400") for m in AUGUST_ON), (NOVEMBER, "0")),
            BY_CATEGORY: table(("Gas", "0", "1200")),
        }
    )
    assert view.headline == "November 2026 was $300.00 under a usual month"
    assert view.summary.startswith("Lower than 3 of the other 3")
    assert sides(view) == {"Lower than usual": [("Gas", "$300.00 less")]}


@pytest.mark.parametrize("lost", [EVERY_MONTH, BY_MONTH, BY_CATEGORY])
def test_what_could_not_be_added_up_is_no_figure(lost: str) -> None:
    view = drawn(**{lost: None})
    assert view.headline.startswith("Can't tell") and not view.blocks


def test_stores_that_could_not_be_read_are_said_to_be_missing() -> None:
    view = drawn(**{BY_STORE: None})
    assert sides(view) and any("could not be read" in limit for limit in view.limits)


def test_a_store_name_that_is_not_known_names_no_store() -> None:
    """It came in after the names were read, so a store's figure would be short of it."""
    view = drawn(**{BY_STORE: table(("Travel", packed(("new shop", "480.00", "480.00"))))})
    (up, _) = [b for b in view.blocks if isinstance(b, Differences)]
    assert not any("by store" in detail for item in up.items for detail in item.details)
    assert any("could not be read" in limit for limit in view.limits)


def test_figures_that_changed_in_between_are_not_shown() -> None:
    """The lines come from one query and the total from another."""
    view = drawn(**{BY_CATEGORY: table(("Gas", "899", "2100"))})
    assert "changed while" in view.summary and not view.blocks


def test_too_little_history_says_so() -> None:
    few = table(("2026-09", "50"), ("2026-10", "400"), (NOVEMBER, "900"))
    view = drawn(**{EVERY_MONTH: few, BY_MONTH: few})
    assert view.headline.startswith("There is too little") and not view.blocks


def test_usual_amounts_in_cents_add_up_to_the_usual_month() -> None:
    sums = {name: Decimal("0.10") for name in "abcdefg"}
    found = usual_amounts({**sums, None: Decimal("-0.10")}, 12)
    assert sum(found.values()) == Decimal("0.05")  # 0.60 / 12
    assert all(amount == amount.quantize(Decimal("0.01")) for amount in found.values())


# --- which months, and what can be opened ---


def test_only_a_full_month_can_be_picked() -> None:
    screen = year("Gas")
    assert screen.picked(MONTHS[1]) is not None and screen.picked(NOVEMBER) is not None
    for pick in (MONTHS[-1], MONTHS[0], "", "2019-01", "2026-11' OR '1'='1"):
        assert screen.picked(pick) is None


def test_year_offers_its_full_months_the_newest_first() -> None:
    def offered(months: list[str]) -> list[str]:
        view = year().draw({BY_MONTH: table(*((m, "9") for m in months)), "unfiled": table()})
        return [o.pick for b in view.blocks if isinstance(b, Choice) for o in b.options]

    assert offered(MONTHS[-5:]) == ["2026-11", "2026-10", "2026-09"]
    assert offered(MONTHS[-4:]) == []  # two full months make no usual one


def test_a_line_is_found_by_its_own_id_only() -> None:
    screen = explain("Dining", "Gas")
    for question_id in (UNFILED, category_question("Gas")):
        found = screen.find(question_id)
        assert found is not None and found.id == question_id
    assert screen.find("Gas") is None and screen.find(category_question("Rent")) is None


# --- against Postgres ---


@pytest.fixture
def screen(built_settings: DbSettings) -> YearScreen:
    with built_settings.connect(APP_ROLE) as conn:
        load_demo(conn, build_clean(DEFAULT_SEED, TODAY))
        conn.execute(
            "update txn set category_id = null where id in (select id from txn"
            " where category_id is not null order by dedupe_key limit 40)"
        )
    return year_screen(built_settings)


def year_screen(settings: DbSettings) -> YearScreen:
    """As the page makes it for each request, with the store names there are now."""
    surface = build_pack(settings, today=lambda: TODAY).surface
    assert surface is not None
    return next(one for one in surface.screens if isinstance(one, YearScreen))


def amount(text: str) -> Decimal:
    return Decimal(text.split()[0].replace("$", "").replace(",", ""))


def test_every_month_adds_up_to_the_cent_from_the_purchases(
    screen: YearScreen, tmp_path: Path
) -> None:
    whole = open_screen(screen, "household_finance", tmp_path, caller=CALLER)
    (choice,) = [b for b in whole["view"]["blocks"] if b["type"] == "choice"]
    picks = [option["pick"] for option in choice["options"]]
    assert len(picks) == 11
    for pick in picks[::4]:
        closer = screen.picked(pick)
        assert closer is not None
        shown = open_screen(closer, "household_finance", tmp_path, caller=CALLER)
        assert shown["error"] is None and not any(q["error"] for q in shown["questions"])
        view = shown["view"]
        figures = [b for b in view["blocks"] if b["type"] == "figure"]
        month, usual = (amount(figure["value"]) for figure in figures[:2])
        total = Decimal(0)
        counted = Decimal(0)
        for block in (b for b in view["blocks"] if b["type"] == "differences"):
            sign = 1 if block["label"].startswith("Higher") else -1
            for item in block["items"]:
                total += sign * amount(item["value"])
                found = open_rows(
                    closer, "household_finance", item["question"], tmp_path, caller=CALLER
                )
                assert found is not None and found["error"] is None and not found["truncated"]
                rows = [Decimal(row[-1]) for row in found["table"]["rows"]]
                assert all(row[0].startswith(pick) for row in found["table"]["rows"])
                assert amount(item["details"][0]) == sum(rows)
                counted += sum(rows)
        assert total == month - usual and counted == month


def test_a_usual_month_is_the_one_home_shows(
    built_settings: DbSettings, screen: YearScreen, tmp_path: Path
) -> None:
    surface = build_pack(built_settings, today=lambda: TODAY).surface
    assert surface is not None and isinstance(surface.letter, LetterScreen)
    home = open_screen(surface.letter.home, "household_finance", tmp_path, caller=CALLER)
    figures = {b["label"]: b for b in home["view"]["blocks"] if b["type"] == "figure"}
    closer = screen.picked(NOVEMBER)
    assert closer is not None
    shown = open_screen(closer, "household_finance", tmp_path, caller=CALLER)
    without = {b["label"]: b for b in shown["view"]["blocks"] if b["type"] == "figure"}
    if "Without Travel" in without:
        said = without["Without Travel"]
        assert f"usually {figures['A usual month']['value']}" in said["note"]
        assert said["value"].removesuffix(" usual") in figures["November 2026"]["note"]
    else:
        assert without["A usual month"]["value"] == figures["A usual month"]["value"]


def test_the_stores_and_the_largest_purchase_are_real(
    built_settings: DbSettings, screen: YearScreen, tmp_path: Path
) -> None:
    with built_settings.connect(APP_ROLE) as conn:
        conn.execute(
            "update txn set amount_cents = -90000, raw_description = 'BLUE DOOR #12',"
            " norm_description = 'BLUE DOOR #12' where id = (select t.id from txn t"
            " join category c on c.id = t.category_id where c.name = 'Dining'"
            " and to_char(posted_on, 'YYYY-MM') = %s and t.superseded_by is null limit 1)",
            (NOVEMBER,),
        )
    closer = year_screen(built_settings).picked(NOVEMBER)
    assert closer is not None
    shown = open_screen(closer, "household_finance", tmp_path, caller=CALLER)
    first = next(b for b in shown["view"]["blocks"] if b["type"] == "differences")["items"][0]
    assert first["label"] == "Dining"
    assert "BLUE DOOR $818.18 more" in first["details"][1]  # 900 less an eleventh of it
    assert first["details"][2].startswith("The largest purchase: BLUE DOOR #12, $900.00 on Nov")


def test_stores_are_named_however_many_ways_they_are_written(
    built_settings: DbSettings, screen: YearScreen, tmp_path: Path
) -> None:
    """600 names of 30 stores: a query that carries them all is refused (#189)."""
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    shops = [f"{letter}{letter}LAMPS {word}" for letter in letters[:15] for word in ("ONE", "TWO")]
    towns = ["", *(f" {letter}TOWN HARBOUR" for letter in letters[:20])]
    with built_settings.connect(APP_ROLE) as conn:
        found = conn.execute(
            "select t.account_id, t.import_batch, c.id from txn t, category c"
            " where c.name = 'Dining' limit 1"
        ).fetchone()
        assert found is not None
        conn.cursor().executemany(
            "insert into txn (account_id, import_batch, category_id, posted_on, amount_cents,"
            " status, raw_description, norm_description, dedupe_key)"
            " values (%s, %s, %s, '2026-11-20', %s, 'posted', %s, %s, %s)",
            [
                (*found, -2200 if shop == shops[0] else -100, shop + town, shop + town, shop + town)
                for shop in shops
                for town in towns
            ],
        )
    opened = year_screen(built_settings)
    vocab = opened.reader.vocab
    assert len(vocab.written(shops[0].lower())) == len(towns)
    assert len(with_stores(vocab)) > MAX_SQL_CHARS
    closer = opened.picked(NOVEMBER)
    assert closer is not None
    shown = open_screen(closer, "household_finance", tmp_path, caller=CALLER)
    assert not any(question["error"] for question in shown["questions"])
    first = next(b for b in shown["view"]["blocks"] if b["type"] == "differences")["items"][0]
    # 21 names at $22.00, less an eleventh of it.
    assert first["label"] == "Dining" and f"{shops[0]} $420.00 more" in first["details"][1]


def test_the_largest_row_of_names_is_under_the_limit_on_a_value() -> None:
    longest = f'["{"f" * HASH}", -9999999999.99, -99999999999.99], '
    assert PACKED * len(longest) < MAX_VALUE_CHARS
