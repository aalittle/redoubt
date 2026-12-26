"""Two names that a person says are one store: what it changes, what it doesn't, and taking it
back. Made-up bank lines, through the real commands and Postgres."""

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from household_finance.categorize import pending_suggestions, propose, rule_for, run_job
from household_finance.flags import Flags
from household_finance.kinds import KINDS, AddRule, describe_add_rule
from household_finance.letter import LetterScreen
from household_finance.reading import FinanceReader, Vocabulary, with_stores
from household_finance.record import FinanceRecord
from household_finance.screens import CategoryQueue, MatchForm, UnmatchForm
from household_finance.spend import build_pack
from household_finance.store_matches import (
    MatchStores,
    describe_match_stores,
    find_store,
    stored_matches,
    stores_now,
)
from household_finance.stores import Same, group_stores
from pydantic import ValidationError
from test_categorize import World
from test_categorize import world as old_world  # noqa: F401 -- a fixture is used by name

from redoubt.approvals import approve
from redoubt.ask import Caller
from redoubt.cli import main
from redoubt.db.settings import SUPERUSER, DbSettings
from redoubt.query_isolation import MAX_SQL_CHARS
from redoubt.screens import open_screen
from redoubt.surface import SurfaceError

TODAY = date(2026, 12, 23)
LINES = (
    ("2026-12-01", "PARCELHUT.CA", "30.00"),
    ("2026-12-02", "PRCLHT MKTP CA*1A2", "12.00"),
    ("2026-12-03", "PRCLHT MKTP CA*9B7", "8.00"),
    ("2026-12-04", "PARCELHUT PRIME", "9.99"),
)
SHORT, FULL = "prclht mktp ca", "parcelhut.ca"


def bring(tmp_path: Path, *lines: tuple[str, str, str]) -> None:
    export = tmp_path / f"{uuid4().hex}.tsv"
    text = "".join(f"{day}\t{name}\t{cost}\t\t4500********0000\n" for day, name, cost in lines)
    export.write_text(text)
    command = ["import", str(export), "--account", "Visa", "--profile", "card_debit_credit"]
    assert main(command) == 0


@pytest.fixture
def world(old_world: World, tmp_path: Path) -> Iterator[World]:  # noqa: F811
    bring(tmp_path, *LINES)
    yield old_world


def match(world: World, name: str = SHORT, store: str = FULL) -> str:
    return world.apply("match_stores", {"name": name, "store": store})


def unmatch(world: World, at: int = 0) -> str:
    one = stored_matches(world.conn)[at]
    draft = UnmatchForm().draft(world.conn, {"match": str(one.id)})
    return world.apply(draft.kind, dict(draft.payload))


def total_at(settings: DbSettings, store: str) -> str | None:
    """What Ask answers, in the same way as the command."""
    reader = build_pack(settings, today=lambda: TODAY).agents[0].reader
    assert reader is not None
    reading = reader.read("How much did I spend this year?", {"merchants": store})
    assert reading.sql is not None, reading.missing
    table = reader.run(reading.sql).table
    assert table is not None
    return table.rows[0][0]


# --- which names are one ---

APART = ["ALPHA SHOP", "BETA SHOP", "BETA SHOP #12", "GAMMA SHOP"]


def test_names_are_joined_under_the_name_that_was_approved() -> None:
    found = group_stores(APART, [Same("beta shop", ("alpha shop", "beta shop"))]).spellings
    assert found == {
        "beta shop": ("ALPHA SHOP", "BETA SHOP", "BETA SHOP #12"),
        "gamma shop": ("GAMMA SHOP",),
    }


def test_two_matches_that_share_a_name_are_one_store_and_the_newest_names_it() -> None:
    first = Same("beta shop", ("alpha shop", "beta shop"))
    second = Same("gamma shop", ("beta shop", "gamma shop"))
    assert list(group_stores(APART, [first, second]).spellings) == ["gamma shop"]
    # Without the first, only what the second one says is left.
    assert group_stores(APART, [second]).spellings["alpha shop"] == ("ALPHA SHOP",)


def test_a_match_with_names_that_are_gone_does_no_harm() -> None:
    same = [Same("old name", ("old name", "alpha shop")), Same("x", ("x", "y"))]
    assert group_stores(APART, same).spellings["old name"] == ("ALPHA SHOP",)
    assert len(group_stores(APART, same).spellings) == 3


def test_a_name_in_a_match_stays_there_when_an_import_changes_the_other_groups() -> None:
    # The bank cut the name short, and later wrote it whole. The short one still counts.
    same = [Same("parcelhut", ("parcelhut", "prclhtmarketpl"))]
    names = ["PARCELHUT", "PRCLHTMARKETPL", "PRCLHTMARKETPLACE"]
    assert group_stores(names, same).spellings == {"parcelhut": tuple(names)}


# --- what it changes ---


def test_nothing_is_joined_until_an_owner_approves(
    world: World, built_settings: DbSettings
) -> None:
    payload = {"name": SHORT, "store": FULL}
    waiting = propose(world.conn, world.owner, world.traces, "match_stores", payload, "r", "t", 1)
    assert total_at(built_settings, FULL) == "30.00"
    refused = approve(world.conn, KINDS, waiting, world.viewer.id, world.traces)
    assert refused.status == "refused" and SHORT in stores_now(world.conn).spellings
    assert approve(world.conn, KINDS, waiting, world.owner.id, world.traces).status == "done"
    assert SHORT not in stores_now(world.conn).spellings


def test_an_answer_counts_both_until_it_is_taken_back(
    world: World, built_settings: DbSettings
) -> None:
    before = stores_now(world.conn)
    match(world)
    assert total_at(built_settings, FULL) == "50.00"
    unmatch(world)
    assert total_at(built_settings, FULL) == "30.00"
    assert total_at(built_settings, SHORT) == "20.00"
    assert stores_now(world.conn) == before


def test_a_later_import_of_the_short_name_counts_too(
    world: World, built_settings: DbSettings, tmp_path: Path
) -> None:
    match(world)
    bring(tmp_path, ("2026-12-10", "PRCLHT MKTP CA*7Z7", "100.00"))
    assert total_at(built_settings, FULL) == "150.00"


def test_taking_back_the_first_of_two_leaves_only_the_second(world: World) -> None:
    match(world)
    match(world, FULL, "parcelhut prime")
    assert list(stores_now(world.conn).spellings).count("parcelhut prime") == 1
    assert not {SHORT, FULL} & set(stores_now(world.conn).spellings)
    unmatch(world, 0)
    now = stores_now(world.conn).spellings
    assert SHORT in now and FULL not in now


def test_the_review_queue_shows_one_store(world: World) -> None:
    match(world)
    groups = {item.label: item.group for item in CategoryQueue().view(world.conn).items}
    assert groups["PRCLHT MKTP CA*1A2"] == groups["PARCELHUT.CA"] == "PARCELHUT.CA"
    assert groups["PARCELHUT PRIME"] == "PARCELHUT PRIME"


def suggested(world: World) -> dict[str, tuple[str, str]]:
    run_job(world.conn, world.owner, world.traces)
    return {s.description: (s.category, s.source) for s in pending_suggestions(world.conn)}


def test_a_rule_that_names_the_store_reaches_the_other_name(world: World) -> None:
    world.apply("add_category", {"names": ["Shopping"]})
    world.rule("parcelhut.ca", "Shopping")
    assert set(suggested(world)) == {"PARCELHUT.CA"}
    match(world)
    rule = AddRule(pattern="parcelhut.ca", match="contains", category="Shopping", priority=1)
    assert ("Matches today", "3 transactions, 3 without a category") in describe_add_rule(
        world.conn, rule
    )
    assert suggested(world) == {
        name: ("Shopping", "rule")
        for name in ("PARCELHUT.CA", "PRCLHT MKTP CA*1A2", "PRCLHT MKTP CA*9B7")
    }
    # Taken back, what rested on it is gone at once, and a new look brings back only the rest.
    unmatch(world)
    assert pending_suggestions(world.conn) == []
    assert set(suggested(world)) == {"PARCELHUT.CA"}


def test_a_rule_for_one_description_reaches_no_other(world: World) -> None:
    world.apply("add_category", {"names": ["Shopping"]})
    world.rule("parcelhut.ca", "Shopping", match="exact")
    match(world)
    assert set(suggested(world)) == {"PARCELHUT.CA"}


def test_a_rule_for_the_descriptions_own_words_goes_first(world: World) -> None:
    world.apply("add_category", {"names": ["Shopping", "Work"]}, 2)
    world.rule("parcelhut.ca", "Shopping", priority=1)
    world.rule("prclht", "Work", priority=900)
    match(world)
    assert suggested(world)["PRCLHT MKTP CA*1A2"] == ("Work", "rule")


def test_a_stores_other_purchases_suggest_for_the_other_name(world: World) -> None:
    world.apply("add_category", {"names": ["Shopping"]})
    item = {"txn": str(world.txn("PARCELHUT.CA")), "was": None, "category": "Shopping"}
    world.apply("set_category", {"items": [item]})
    assert suggested(world) == {}
    match(world)
    assert suggested(world)["PRCLHT MKTP CA*1A2"] == ("Shopping", "store")
    unmatch(world)
    assert pending_suggestions(world.conn) == []


def test_a_proposed_rule_may_not_reach_a_matched_row_that_was_left_out(world: World) -> None:
    world.apply("add_category", {"names": ["Shopping"]})
    match(world)
    chosen = [world.txn("PARCELHUT.CA")]
    found = rule_for(world.conn, chosen, "Shopping", others_left_out=True)
    assert found is not None and found[0].match == "exact"


def test_a_price_rise_is_seen_across_the_two_names(
    world: World, built_settings: DbSettings, tmp_path: Path
) -> None:
    months = [(f"2026-{month}-15", "STREAMLY", "16.49") for month in ("09", "10", "11")]
    bring(tmp_path, *months, ("2026-12-15", "SMLY SERVICES", "18.99"))

    def flagged() -> list[Any]:
        surface = build_pack(built_settings, today=lambda: TODAY).surface
        assert surface is not None and isinstance(surface.letter, LetterScreen)
        caller = Caller(uuid4(), "owner", "web", uuid4())
        found = open_screen(surface.letter, "household_finance", world.traces, caller=caller)
        assert all(question["error"] is None for question in found["questions"])
        blocks = [b for b in found["view"]["blocks"] if b["type"] == "paragraph"]
        return [way["label"] for block in blocks for way in block["ways"]]

    assert flagged() == []
    match(world, "smly services", "streamly")
    assert flagged() == ["Expected: STREAMLY went up by $2.50 a month"]


def test_homes_checks_fit_in_a_query_however_many_names_there_are() -> None:
    names = [f"{'X' * 60}{n}Q" for n in range(400)]
    lowered = [name.lower() for name in names]
    vocab = Vocabulary.from_names(names, [], [], same=[Same(lowered[0], lowered)])
    assert len(with_stores(vocab)) > MAX_SQL_CHARS
    asked = Flags(FinanceReader(vocab, TODAY, lambda _: pytest.fail("no SQL")), TODAY).questions()
    assert all(len(question.reading.sql or "") < MAX_SQL_CHARS for question in asked)


def test_no_total_is_given_while_the_matches_can_not_be_read(
    world: World, built_settings: DbSettings
) -> None:
    with built_settings.connect(SUPERUSER, autocommit=True) as admin:
        admin.execute("drop view ask.store_matches")
    reader = build_pack(built_settings, today=lambda: TODAY).agents[0].reader
    assert reader is not None
    reading = reader.read("How much did I spend this year?", {})
    assert reading.sql is None and any("db setup" in why for why in reading.missing)


# --- the card, and what is refused ---


def test_the_card_counts_from_the_database_and_names_every_way(world: World) -> None:
    world.apply("add_category", {"names": ["Shopping", "Work"]}, 2)
    for name, category in (("PARCELHUT.CA", "Shopping"), ("PRCLHT MKTP CA*1A2", "Work")):
        item = {"txn": str(world.txn(name)), "was": None, "category": category}
        world.apply("set_category", {"items": [item]})
    card = dict(describe_match_stores(world.conn, MatchStores(name=SHORT, store=FULL)))
    assert card["PRCLHT MKTP CA"] == (
        "2 transactions, 20.00 out, from 2026-12-02 to 2026-12-03, filed under Work"
    )
    assert card["PARCELHUT.CA"].startswith("1 transaction, 30.00 out, on 2026-12-01")
    assert "will not suggest one" in card["Categories"]
    match(world)
    card = dict(describe_match_stores(world.conn, MatchStores(name="parcelhut prime", store=FULL)))
    assert card["PARCELHUT.CA is also written"] == "PRCLHT MKTP CA"


def test_what_is_one_store_already_or_does_not_exist_is_refused(world: World) -> None:
    assert "applied" in match(world)
    assert "may be part of another" in match(world)
    assert "may be part of another" in match(world, FULL, SHORT)
    assert "no store called 'NOWHERE'" in match(world, "nowhere")
    assert world.count("store_match") == 1
    one = stored_matches(world.conn)[0]
    wrong = {"match": one.id, "name": "corner bakery", "store": one.store}
    assert "not in use" in world.apply("unmatch_stores", wrong)
    unmatch(world)
    right = {"match": one.id, "name": one.name, "store": one.store}
    assert "not in use" in world.apply("unmatch_stores", right)
    with pytest.raises(ValidationError, match="itself"):
        MatchStores(name=FULL, store=FULL)


def test_a_store_is_found_by_any_way_it_is_written(world: World) -> None:
    stores = stores_now(world.conn)
    for text in ("prclht mktp ca", " PRCLHT  MKTP CA*555 ", "Prclht Mktp Ca"):
        assert find_store(stores, text) == SHORT
    with pytest.raises(ValueError, match=r"there is PARCELHUT PRIME, PARCELHUT\.CA"):
        find_store(stores, "parcelhut")
    for text in ("", "  "):
        with pytest.raises(ValueError, match="no store called"):
            find_store(stores, text)


def test_the_forms_propose_and_take_back(world: World) -> None:
    draft = MatchForm().draft(world.conn, {"name": "PRCLHT MKTP CA*1A2", "store": "Parcelhut.ca"})
    assert dict(draft.payload) == {"name": SHORT, "store": FULL}
    world.apply(draft.kind, dict(draft.payload))
    (taught,) = FinanceRecord().read(world.conn).taught
    assert taught.label == "PRCLHT MKTP CA is PARCELHUT.CA" and taught.form == UnmatchForm.name
    for values, why in (
        ({"name": SHORT, "store": FULL}, "one store already"),
        ({"name": SHORT}, "no store called"),
    ):
        with pytest.raises(SurfaceError, match=why):
            MatchForm().draft(world.conn, values)
    undo = UnmatchForm().draft(world.conn, taught.values)
    world.apply(undo.kind, dict(undo.payload))
    assert FinanceRecord().read(world.conn).taught == []
    with pytest.raises(SurfaceError, match="not in use"):
        UnmatchForm().draft(world.conn, taught.values)


def test_the_commands(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    def run(*args: str, code: int = 0) -> str:
        capsys.readouterr()
        assert main(["store", *args, "--as", "owner"]) == code
        said = capsys.readouterr()
        return said.out + said.err

    out = run("match", "prclht mktp ca", "parcelhut.ca")
    assert main(["approve", out.split()[-1], "--as", "owner"]) == 0
    (one,) = stored_matches(world.conn)
    assert run("list") == f"{one.id}  PRCLHT MKTP CA  is  PARCELHUT.CA\n"
    assert "one store already" in run("match", "prclht mktp ca", "parcelhut.ca", code=1)
    assert main(["approve", run("unmatch", str(one.id)).split()[-1], "--as", "owner"]) == 0
    assert "No names are matched" in run("list")
    assert "there is no match" in run("unmatch", str(one.id), code=1)
