"""Rules and categorizing, driven through the real commands on made-up bank lines."""

import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from household_finance.categorize import (
    CategorizeError,
    approve_above,
    correct,
    first_match,
    pending_suggestions,
    propose,
    reject_suggestions,
    rule_for,
    run_job,
    set_categories,
)
from household_finance.categorize import Rule as JobRule
from household_finance.kinds import KINDS, category_name, matches, rule_pattern
from psycopg.rows import TupleRow

from redoubt.approvals import ProposalError, approve, list_pending, reject
from redoubt.cli import main
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.members import Member, find_member
from redoubt.trace import Blocked, read_trace

LINES = """\
2026-12-01\tFRESH MART #1 TORONTO\t40.00\t\t4500********0000
2026-12-02\tFRESH MART #2 TORONTO\t2.50\t\t4500********0000
2026-12-03\tCORNER BAKERY\t7.25\t\t4500********0000
2026-12-04\tMYSTERY SHOP\t99.00\t\t4500********0000
"""


class World:
    def __init__(self, conn: psycopg.Connection[TupleRow], traces: Path) -> None:
        self.conn, self.traces = conn, traces
        self.owner = find_member(conn, "owner")
        row = conn.execute(
            "with u as (insert into app_user (display_name) values ('vic') returning id)"
            " insert into membership (household_id, user_id, role)"
            " select h.id, u.id, 'viewer' from u, household h returning id"
        ).fetchone()
        assert row is not None
        self.viewer = Member(row[0], "vic", "viewer")

    def apply(self, kind: str, payload: dict[str, object], rows: int | None = 1) -> str:
        """Propose and approve, returning the outcome's message."""
        proposal = propose(self.conn, self.owner, self.traces, kind, payload, "r", "test", rows)
        return approve(self.conn, KINDS, proposal, self.owner.id, self.traces).message

    def rule(
        self, pattern: str, category: str, match: str = "contains", priority: int = 100
    ) -> str:
        payload = {"pattern": pattern, "match": match, "category": category, "priority": priority}
        return self.apply("add_rule", payload)

    def txn(self, description: str) -> UUID:
        row = self.conn.execute(
            "select id from txn where norm_description = %s", (description,)
        ).fetchone()
        assert row is not None
        return row[0]

    def categories(self) -> dict[str, tuple[str, str]]:
        rows = self.conn.execute(
            "select t.norm_description, c.name, t.category_source from txn t"
            " join category c on c.id = t.category_id"
        ).fetchall()
        return {row[0]: (row[1], row[2]) for row in rows}

    def proposals(self) -> Counter[str]:
        """How many of each kind were ever made."""
        return Counter(r[0] for r in self.conn.execute("select kind from proposal").fetchall())

    def count(self, table: str) -> object:
        row = self.conn.execute(f"select count(*) from {table}".encode()).fetchone()
        assert row is not None
        return row[0]


@pytest.fixture
def world(
    built_settings: DbSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[World]:
    monkeypatch.setenv("REDOUBT_DATABASE", built_settings.database)
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("HOME", str(tmp_path))
    export = tmp_path / "card.tsv"
    export.write_text(LINES)
    command = ["import", str(export), "--account", "Visa", "--kind", "credit"]
    assert main([*command, "--profile", "card_debit_credit"]) == 0
    with built_settings.connect(APP_ROLE, autocommit=True) as conn:
        yield World(conn, tmp_path / "traces")


def test_from_import_to_a_category_question(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(*argv: str) -> str:
        capsys.readouterr()
        assert main(list(argv)) == 0, capsys.readouterr().err
        return capsys.readouterr().out

    def approve_proposed(out: str) -> None:
        found = re.search(r"redoubt approve (\S+)", out)
        assert found is not None
        run("approve", found[1], "--as", "owner")

    me = ("--as", "owner")
    approve_proposed(run("category", "add", "Groceries", "Eating Out", *me))
    approve_proposed(run("rule", "add", "fresh mart", "Groceries", *me))
    out = run("categorize", *me)
    assert "2 suggested by rules, 2 matched no rule" in out
    assert world.categories() == {}  # suggesting changes nothing

    out = run("suggestions", *me)
    assert "Groceries (rule, 1.00)  1 x  FRESH MART #1 TORONTO" in out
    assert "1 x  MYSTERY SHOP" in out
    assert run("suggestions", "--approve-above", "0.9", *me) == "2 transactions categorized\n"
    assert world.categories() == {
        "FRESH MART #1 TORONTO": ("Groceries", "rule"),
        "FRESH MART #2 TORONTO": ("Groceries", "rule"),
    }
    out = run("ask", "How much did I spend on Groceries in December 2026?", "--as", "owner")
    assert "42.50" in out

    out = run("correct", str(world.txn("CORNER BAKERY")), "Eating Out", *me)
    assert world.categories()["CORNER BAKERY"] == ("Eating Out", "human")
    approve_proposed(out)  # the rule for next time
    rows = world.conn.execute("select pattern, match_kind from rule order by id").fetchall()
    assert rows == [("FRESH MART", "contains"), ("CORNER BAKERY", "exact")]

    # Every changed transaction traces to an approval (the "no unapproved writes" metric).
    logged = world.conn.execute(
        "select count(distinct w.target_id) from write_log w"
        " join approval a on a.id = w.approval_id where w.target_table = 'txn'"
        " and a.decision = 'approved'"
    ).fetchone()
    assert logged == (3,)


# --- the job ---


def test_the_job_repeats_without_piling_up_and_keeps_decided_rows(world: World) -> None:
    world.apply("add_category", {"names": ["Groceries"]})
    world.rule("FRESH", "Groceries")
    assert run_job(world.conn, world.owner, world.traces).suggested == 2
    assert run_job(world.conn, world.owner, world.traces).suggested == 2
    assert world.count("category_suggestion") == 2
    approve_above(world.conn, world.owner, world.traces, 0.5)
    again = run_job(world.conn, world.owner, world.traces)
    assert (again.suggested, again.unmatched) == (0, 2)
    rows = world.conn.execute("select status, count(*) from category_suggestion group by 1")
    assert rows.fetchall() == [("approved", 2)]
    trace = next(world.traces.glob(f"*/{again.job_id}.jsonl")).read_text()
    assert "no_rule_match (2 transactions)" in trace


def test_rules_run_in_priority_order_then_by_age(world: World) -> None:
    world.apply("add_category", {"names": ["A", "B", "C"]}, 3)
    world.rule("FRESH", "A")
    world.rule("MART", "B")  # same priority, newer: loses to A
    world.rule("MART #2", "C", priority=1)
    run_job(world.conn, world.owner, world.traces)
    found = {s.description: s.category for s in pending_suggestions(world.conn)}
    assert found == {"FRESH MART #1 TORONTO": "A", "FRESH MART #2 TORONTO": "C"}


def test_hidden_and_transfer_rows_get_no_suggestion(world: World) -> None:
    world.apply("add_category", {"names": ["A"]})
    world.rule("FRESH", "A")
    one, two = world.txn("FRESH MART #1 TORONTO"), world.txn("FRESH MART #2 TORONTO")
    world.conn.execute("update txn set superseded_by = %s where id = %s", (two, one))
    world.conn.execute("update txn set transfer_pair_id = %s where id = %s", (uuid4(), two))
    assert run_job(world.conn, world.owner, world.traces).suggested == 0


def suggested(world: World) -> dict[str, tuple[str, str, float | None]]:
    run_job(world.conn, world.owner, world.traces)
    waiting = pending_suggestions(world.conn)
    return {s.description: (s.category, s.source, s.confidence) for s in waiting}


def test_a_new_spelling_gets_its_stores_category_and_waits_for_a_person(world: World) -> None:
    world.apply("add_category", {"names": ["A", "B"]}, 2)
    correct(world.conn, world.owner, world.traces, [world.txn("FRESH MART #1 TORONTO")], "A")
    result = run_job(world.conn, world.owner, world.traces)
    assert (result.suggested, result.by_store, result.unmatched) == (0, 1, 2)
    assert result.summary == "0 suggested by rules, 1 by the store's other purchases"
    assert suggested(world) == {"FRESH MART #2 TORONTO": ("A", "store", None)}
    assert "store_has_one_category (1 transactions)" in "".join(
        path.read_text() for path in world.traces.glob("*/*.jsonl")
    )
    # It has no score, so the approval by confidence leaves it, even above 0.
    assert approve_above(world.conn, world.owner, world.traces, 0) is None
    items = [{"txn": str(world.txn("FRESH MART #2 TORONTO")), "was": None, "category": "A"}]
    world.apply("set_category", {"items": items})
    assert world.categories()["FRESH MART #2 TORONTO"] == ("A", "store")


def test_a_rule_comes_before_the_stores_other_purchases(world: World) -> None:
    world.apply("add_category", {"names": ["A", "B"]}, 2)
    correct(world.conn, world.owner, world.traces, [world.txn("FRESH MART #1 TORONTO")], "A")
    world.rule("MART #2", "B")
    assert suggested(world) == {"FRESH MART #2 TORONTO": ("B", "rule", 1.0)}


def test_a_store_filed_under_two_categories_suggests_neither(world: World) -> None:
    world.apply("add_category", {"names": ["A", "B"]}, 2)
    world.conn.execute(
        "update txn set norm_description = 'FRESH MART #3 TORONTO'"
        " where norm_description = 'MYSTERY SHOP'"
    )
    correct(world.conn, world.owner, world.traces, [world.txn("FRESH MART #1 TORONTO")], "A")
    assert set(suggested(world)) == {"FRESH MART #2 TORONTO", "FRESH MART #3 TORONTO"}
    correct(world.conn, world.owner, world.traces, [world.txn("FRESH MART #2 TORONTO")], "B")
    assert suggested(world) == {}


def test_a_rejected_store_suggestion_does_not_come_back(world: World) -> None:
    world.apply("add_category", {"names": ["A"]})
    correct(world.conn, world.owner, world.traces, [world.txn("FRESH MART #1 TORONTO")], "A")
    assert list(suggested(world)) == ["FRESH MART #2 TORONTO"]
    waiting = [s.txn for s in pending_suggestions(world.conn)]
    assert reject_suggestions(world.conn, world.owner, world.traces, waiting) == 1
    assert suggested(world) == {}
    assert run_job(world.conn, world.owner, world.traces).rejected == 1


def test_a_viewer_can_change_nothing(world: World) -> None:
    world.apply("add_category", {"names": ["A"]})
    world.rule("FRESH", "A")
    run_job(world.conn, world.owner, world.traces)
    with pytest.raises(CategorizeError, match="only an owner"):
        run_job(world.conn, world.viewer, world.traces)
    with pytest.raises(ProposalError, match="only an owner"):
        approve_above(world.conn, world.viewer, world.traces, 0.5)
    with pytest.raises(ProposalError, match="only an owner"):
        correct(world.conn, world.viewer, world.traces, [world.txn("MYSTERY SHOP")], "A")
    assert world.categories() == {}
    assert main(["categorize", "--as", "vic"]) == 1
    with pytest.raises(CategorizeError, match="only an owner"):
        reject_suggestions(world.conn, world.viewer, world.traces, [])
    events = [e for path in world.traces.glob("*/*.jsonl") for e in read_trace(path)]
    refused = [e for e in events if isinstance(e, Blocked) and e.what == "role"]
    assert len(refused) == 3  # the job, the command and the rejection
    assert all(e.by == world.viewer.id and not e.private for e in refused)


# --- applying ---


def test_a_category_changed_since_the_proposal_is_not_overwritten(world: World) -> None:
    world.apply("add_category", {"names": ["A", "B"]}, 2)
    txn = str(world.txn("MYSTERY SHOP"))
    late = propose(
        world.conn,
        world.owner,
        world.traces,
        "set_category",
        {"items": [{"txn": txn, "was": None, "category": "B"}]},
        "r",
        "test",
        1,
    )
    correct(world.conn, world.owner, world.traces, [UUID(txn)], "A")
    outcome = approve(world.conn, KINDS, late, world.owner.id, world.traces)
    assert outcome.status == "failed" and "another category since" in outcome.message
    assert world.categories()["MYSTERY SHOP"] == ("A", "human")


def test_one_bad_item_undoes_the_whole_batch(world: World) -> None:
    world.apply("add_category", {"names": ["A"]})
    good = {"txn": str(world.txn("MYSTERY SHOP")), "was": None, "category": "A"}
    bakery = str(world.txn("CORNER BAKERY"))
    for bad, why in (
        ({"txn": str(uuid4()), "was": None, "category": "A"}, "there is no transaction"),
        ({"txn": bakery, "was": None, "category": "Nope"}, "no category named 'Nope'"),
    ):
        outcome = set_categories(world.conn, world.owner, world.traces, [good, bad], "r", "test")
        assert outcome.status == "failed" and why in outcome.message
        assert world.categories() == {}


def test_only_suggestions_at_or_above_the_threshold_are_approved(world: World) -> None:
    world.apply("add_category", {"names": ["A"]})
    world.rule("FRESH", "A")
    run_job(world.conn, world.owner, world.traces)
    low = world.txn("FRESH MART #2 TORONTO")  # as a model's suggestion will be, one day
    world.conn.execute(
        "update category_suggestion set confidence = 0.5, source = 'model' where txn_id = %s",
        (low,),
    )
    approve_above(world.conn, world.owner, world.traces, 0.9)
    assert list(world.categories()) == ["FRESH MART #1 TORONTO"]
    approve_above(world.conn, world.owner, world.traces, 0.5)
    assert world.categories()["FRESH MART #2 TORONTO"] == ("A", "model")


def test_a_replaced_pending_row_cannot_be_categorized(world: World) -> None:
    world.apply("add_category", {"names": ["A"]})
    one, two = world.txn("MYSTERY SHOP"), world.txn("CORNER BAKERY")
    world.conn.execute("update txn set superseded_by = %s where id = %s", (two, one))
    items = [{"txn": str(one), "was": None, "category": "A"}]
    outcome = set_categories(world.conn, world.owner, world.traces, items, "r", "test")
    assert "replaced" in outcome.message
    assert world.categories() == {}


def test_a_correction_is_recorded_as_one(world: World) -> None:
    world.apply("add_category", {"names": ["A", "B"]}, 2)
    world.rule("FRESH", "A")
    run_job(world.conn, world.owner, world.traces)
    txn = world.txn("FRESH MART #1 TORONTO")
    outcome, rule = correct(world.conn, world.owner, world.traces, [txn], "B")
    assert outcome.status == "done" and rule is not None
    assert world.categories() == {"FRESH MART #1 TORONTO": ("B", "human")}
    rows = world.conn.execute(
        "select status, decided_by from category_suggestion where txn_id = %s", (txn,)
    ).fetchall()
    assert rows == [("corrected", world.owner.id)]
    # The exact rule from the correction beats the broad one next time.
    assert world.count("rule") == 1  # proposed only


# --- the rule for a store that is written in several ways ---


def buy(world: World, *descriptions: str) -> list[UUID]:
    """One more transaction for each description, copied from an imported one."""
    made: list[UUID] = []
    for description in descriptions:
        row = world.conn.execute(
            "insert into txn (account_id, posted_on, amount_cents, status, raw_description,"
            " norm_description, import_batch, dedupe_key)"
            " select account_id, posted_on, amount_cents, status, %s, %s, import_batch, %s"
            " from txn order by id limit 1 returning id",
            (description, description, str(uuid4())),
        ).fetchone()
        assert row is not None
        made.append(row[0])
    return made


def rule_after(
    world: World, txns: list[UUID], category: str = "A", decide: bool = True
) -> tuple[str, str, int] | None:
    """Correct these rows, and read the rule that then waits. It is rejected unless told not to."""
    outcome, rule = correct(world.conn, world.owner, world.traces, txns, category)
    assert (outcome.status, outcome.changes) == ("done", len(txns)), outcome.message
    if rule is None:
        return None
    row = world.conn.execute(
        "select payload->>'pattern', payload->>'match', (payload->>'priority')::int"
        " from proposal where id = %s and kind = 'add_rule' and status = 'pending'",
        (rule,),
    ).fetchone()
    assert row is not None
    if decide:
        reject(world.conn, KINDS, rule, world.owner.id, world.traces)
    return row[0], row[1], row[2]


@pytest.mark.parametrize(
    ("written", "rule"),
    [
        (("BLUE DOOR", "BLUE DOOR"), ("BLUE DOOR", "exact", 50)),
        (("BLUE DOOR #1", "BLUE DOOR #2"), ("BLUE DOOR", "prefix", 75)),
        # The store's name is BLUE DOOR TORONTO, which is in neither description.
        (("BLUE DOOR #1 TORONTO", "BLUE DOOR #2 TORONTO"), ("BLUE DOOR", "prefix", 75)),
        (("BLUE DOOR #1", "SQ *BLUE DOOR"), ("BLUE DOOR", "contains", 75)),
        # No text is in both, so the one that matches more rows.
        (("BLUE DOOR #1", "BLUE DOOR #2", "BLUEDOOR*77"), ("BLUE DOOR", "prefix", 75)),
        # A short name is looked for only at the start: ESSO is in ESPRESSO BAR.
        (("ESSO #1", "ESSO #2", "SQ *ESSO"), ("ESSO", "prefix", 75)),
        (("ESSO", "SQ *ESSO"), ("ESSO", "exact", 50)),
        (("BP #1", "BP #2"), ("BP #1", "exact", 50)),
        # A number in the name stays in the rule. Never `prefix THE`, `PIER` or `FOREVER`.
        (("THE 1 STOP SHOP #1", "THE 1 STOP SHOP #2"), ("THE 1 STOP SHOP", "prefix", 75)),
        (("PIER 1 IMPORTS #12", "PIER 1 IMPORTS #15"), ("PIER 1 IMPORTS", "prefix", 75)),
        (("FOREVER 21 #55", "FOREVER 21 #56"), ("FOREVER 21", "prefix", 75)),
        (("E-TRANSFER 123 BOB", "E-TRANSFER 456 BOB"), ("E-TRANSFER 123 BOB", "exact", 50)),
        # One odd line can't widen it.
        (("THE BAY #1", "THE BAY #2", "THE #9 BAY"), ("THE BAY", "prefix", 75)),
        # Two stores.
        (("BLUE DOOR #1", "BLUE DOOR CAFE"), ("BLUE DOOR #1", "exact", 50)),
    ],
)
def test_the_rule_for_a_store_with_several_spellings(
    world: World, written: tuple[str, ...], rule: tuple[str, str, int]
) -> None:
    world.apply("add_category", {"names": ["A"]})
    assert rule_after(world, buy(world, *written)) == rule


def test_a_wider_rule_never_reaches_what_was_not_chosen(world: World) -> None:
    world.apply("add_category", {"names": ["A", "B"]}, 2)
    exact = ("BLUE DOOR #1", "exact", 50)
    # Another store, even one that has the same category.
    (cafe,) = buy(world, "BLUE DOOR CAFE")
    items = [{"txn": str(cafe), "was": None, "category": "A"}]
    set_categories(world.conn, world.owner, world.traces, items, "r", "test")
    assert rule_after(world, buy(world, "BLUE DOOR #1", "BLUE DOOR #2")) == exact
    world.conn.execute("update txn set superseded_by = %s where id = %s", (world.txn(LEFT), cafe))
    # A row of the same store that was left out, and then one that has another category.
    (left,) = buy(world, "BLUE DOOR #3")
    assert rule_after(world, buy(world, "BLUE DOOR #1", "BLUE DOOR #2")) == exact
    items = [{"txn": str(left), "was": None, "category": "B"}]
    set_categories(world.conn, world.owner, world.traces, items, "r", "test")
    assert rule_after(world, buy(world, "BLUE DOOR #1", "BLUE DOOR #2")) == exact
    # Once nothing stands in the way, the same rows give the wider rule.
    world.conn.execute("update txn set superseded_by = %s where id = %s", (world.txn(LEFT), left))
    wide = ("BLUE DOOR", "prefix", 75)
    assert rule_after(world, buy(world, "BLUE DOOR #1", "BLUE DOOR #2")) == wide


LEFT = "MYSTERY SHOP"


def test_a_rule_that_is_there_already_is_not_proposed_again(world: World) -> None:
    world.apply("add_category", {"names": ["A", "B"]}, 2)
    world.rule("BLUE DOOR", "A", "prefix")
    assert rule_after(world, buy(world, "BLUE DOOR #1", "BLUE DOOR #2")) is None


def test_only_what_no_rule_covers_gets_a_rule(world: World) -> None:
    world.apply("add_category", {"names": ["A"]})
    world.rule("BLUE DOOR", "A", "prefix")
    rows = buy(world, "BLUE DOOR #1", "BLUE DOOR #1", "BLUEDOOR*77")
    assert rule_after(world, rows) == ("BLUEDOOR*77", "exact", 50)


def test_the_same_rule_does_not_wait_twice(world: World) -> None:
    world.apply("add_category", {"names": ["A"]})
    first = rule_after(world, buy(world, "BLUE DOOR #1", "BLUE DOOR #2"), decide=False)
    assert first == ("BLUE DOOR", "prefix", 75)
    assert rule_after(world, buy(world, "BLUE DOOR #1", "BLUE DOOR #2")) is None


def test_another_stores_wider_rule_can_not_make_a_new_one_useless(world: World) -> None:
    world.apply("add_category", {"names": ["A", "B"]}, 2)
    world.rule("PIER", "B", "prefix", 75)
    rows = buy(world, "PIERRE DENTAL #1", "PIERRE DENTAL #2")
    assert rule_after(world, rows) == ("PIERRE DENTAL #1", "exact", 50)


def test_an_exact_rule_does_not_reach_a_row_that_was_seen_and_left_out(world: World) -> None:
    world.apply("add_category", {"names": ["A"]})
    one, two, _left, other = buy(world, "BLUE DOOR", "BLUE DOOR", "BLUE DOOR", "BLUEDOOR*7")
    found = rule_for(world.conn, [one, two, other], "A", others_left_out=True)
    assert found is not None and (found[0].pattern, found[0].match) == ("BLUEDOOR*7", "exact")
    assert rule_for(world.conn, [one, two], "A", others_left_out=True) is None
    # `redoubt correct` shows no other rows, so nothing was left out.
    assert rule_for(world.conn, [one], "A") is not None


def test_a_store_whose_rule_says_otherwise_gets_an_exact_one(world: World) -> None:
    """Of two wide rules the older one wins. An exact one comes before both."""
    world.apply("add_category", {"names": ["A", "B"]}, 2)
    world.rule("BLUE DOOR", "B", "prefix")
    rows = buy(world, "BLUE DOOR #1", "BLUE DOOR #1", "BLUE DOOR #2")
    assert rule_after(world, rows) == ("BLUE DOOR #1", "exact", 50)


def test_correcting_one_row_still_beats_its_stores_rule(world: World) -> None:
    world.apply("add_category", {"names": ["A", "B"]}, 2)
    first = rule_after(world, buy(world, "BLUE DOOR #1", "BLUE DOOR #2"))
    later = rule_after(world, buy(world, "BLUE DOOR GIFT CARDS"), "B")
    for rule, category in ((first, "A"), (later, "B")):
        assert rule is not None
        world.rule(rule[0], category, rule[1], rule[2])
    buy(world, "BLUE DOOR GIFT CARDS", "BLUE DOOR #9")
    run_job(world.conn, world.owner, world.traces)
    found = {s.description: s.category for s in pending_suggestions(world.conn)}
    assert found == {"BLUE DOOR GIFT CARDS": "B", "BLUE DOOR #9": "A"}


def test_a_correction_of_several_rows_is_all_or_nothing(world: World) -> None:
    world.apply("add_category", {"names": ["A", "B"]}, 2)
    rows = buy(world, "BLUE DOOR #1", "BLUE DOOR #2")
    correct(world.conn, world.owner, world.traces, rows[1:], "B")
    before = world.proposals()
    outcome, rule = correct(world.conn, world.owner, world.traces, rows, "A")
    assert "another category since" in outcome.message and rule is None
    assert world.categories() == {"BLUE DOOR #2": ("B", "human")}
    with pytest.raises(CategorizeError, match="no transaction"):
        correct(world.conn, world.owner, world.traces, [rows[0], uuid4()], "A")
    assert world.proposals() - before == {"set_category": 1}  # the refused batch, and no rule


def test_duplicate_categories_and_rules_are_refused(world: World) -> None:
    world.apply("add_category", {"names": ["Groceries"]})
    assert "already a category" in world.apply("add_category", {"names": ["groceries"]})
    assert "no category" in world.rule("FRESH", "Nope")
    world.rule("FRESH", "Groceries")
    assert "already a rule" in world.rule("fresh", "Groceries")
    assert (world.count("category"), world.count("rule")) == (1, 1)


@pytest.mark.parametrize("name", ["", "A,B", "any", "None", "income", "INCOME", "x" * 41])
def test_bad_category_names(name: str) -> None:
    with pytest.raises(ValueError):
        category_name(name)


def test_patterns_and_matching() -> None:
    assert rule_pattern("  fresh   mart ") == "FRESH MART"
    greek = "\u03c4\u03b1\u0390\u03b6\u03c9 shop"  # upper-casing this undoes its normalizing
    assert rule_pattern(rule_pattern(greek)) == rule_pattern(greek)
    assert matches(greek, rule_pattern(greek), "exact")
    assert matches("CAF\u00c9 ROMA", rule_pattern("caf\u00e9"), "prefix")
    for short in ("", "ab", " a "):
        with pytest.raises(ValueError):
            rule_pattern(short)
    assert matches("Fresh Mart #1", "FRESH", "prefix")
    assert not matches("The Fresh Mart", "FRESH", "prefix")
    assert matches("The Fresh Mart", "FRESH", "contains")
    assert not matches("Fresh Mart", "FRESH", "exact")
    assert first_match("x", [JobRule(1, "YYY", "contains", 1)]) is None


@pytest.mark.parametrize(
    ("kind", "payload"),
    [
        ("add_category", {"names": []}),
        ("add_category", {"names": ["A", "a"]}),
        ("add_rule", {"pattern": "abc", "match": "regex", "category": "A", "priority": 1}),
        ("add_rule", {"pattern": "abc", "match": "exact", "category": "A", "priority": 0}),
        ("set_category", {"items": []}),
        (
            "set_category",
            {"items": [{"txn": str(UUID(int=1)), "was": None, "category": c} for c in "AB"]},
        ),
    ],
)
def test_bad_payloads_are_refused(world: World, kind: str, payload: dict[str, object]) -> None:
    with pytest.raises(ProposalError):
        propose(world.conn, world.owner, world.traces, kind, payload, "r", "test")


# --- the card and the lists ---


def test_the_card_shows_every_group_of_a_long_batch(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.apply("add_category", {"names": ["A"]})
    batch = world.conn.execute("select account_id, import_batch from txn limit 1").fetchone()
    assert batch is not None
    items: list[dict[str, object]] = []
    for n in range(40):
        row = world.conn.execute(
            "insert into txn (account_id, import_batch, posted_on, amount_cents, status,"
            " raw_description, norm_description, dedupe_key)"
            " values (%s, %s, '2026-12-05', -100, 'posted', 'x', %s, %s) returning id",
            (*batch, f"STORE {n % 20:02}", f"k{n}"),
        ).fetchone()
        assert row is not None
        items.append({"txn": str(row[0]), "was": None, "category": "A"})
    propose(
        world.conn, world.owner, world.traces, "set_category", {"items": items}, "r", "test", 40
    )
    (pending,) = list_pending(world.conn, KINDS, world.owner.id)
    assert pending.summary == tuple(("2 x, -2.00", f"STORE {n:02} => A") for n in range(20))
    capsys.readouterr()
    main(["proposals", "--as", "vic"])
    out = capsys.readouterr().out
    assert "STORE 19 => A" in out and "--full" in out and str(items[0]["txn"]) not in out
    main(["proposals", "--as", "vic", "--full"])
    assert str(items[0]["txn"]) in capsys.readouterr().out.replace("\n    | ", "")


def test_a_rules_card_says_how_far_it_reaches(world: World) -> None:
    world.apply("add_category", {"names": ["A"]})
    payload = {"pattern": "FRESH", "match": "contains", "category": "A", "priority": 100}
    propose(world.conn, world.owner, world.traces, "add_rule", payload, "r", "test", 1)
    (pending,) = list_pending(world.conn, KINDS, world.owner.id)
    assert pending.summary[0] == ("Matches today", "2 transactions, 2 without a category")
    assert ("1 x", "FRESH MART #1 TORONTO") in pending.summary


def test_hostile_descriptions_stay_on_their_line(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = "x\n  9 x  FAKE\x1b[2J" + " " * 100 + "y"
    world.conn.execute(
        "update txn set norm_description = %s where norm_description = 'MYSTERY SHOP'", (bad,)
    )
    capsys.readouterr()
    assert main(["suggestions", "--as", "vic"]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\n  9 x" not in out and " " * 20 not in out


@pytest.mark.parametrize("value", ["nan", "1.1", "-0.1", "x"])
def test_a_confidence_must_be_between_0_and_1(value: str) -> None:
    with pytest.raises(SystemExit):
        main(["suggestions", f"--approve-above={value}"])


# --- leaving a category out of totals (#89) ---


def in_totals(world: World, name: str = "Card payments") -> bool:
    row = world.conn.execute("select in_totals from category where name = %s", (name,)).fetchone()
    assert row is not None
    return row[0]


@pytest.fixture
def card_payment(world: World) -> World:
    """A payment to the card, which comes in as money received, in its own category."""
    world.apply("add_category", {"names": ["Card payments", "Groceries", "Income"]}, 3)
    payment, mart = world.txn("MYSTERY SHOP"), world.txn("FRESH MART #1 TORONTO")
    world.conn.execute("update txn set amount_cents = 9900 where id = %s", (payment,))
    items = [
        {"txn": str(payment), "was": None, "category": "Card payments"},
        {"txn": str(mart), "was": None, "category": "Groceries"},
    ]
    world.apply("set_category", {"items": items}, 2)
    return world


def test_a_left_out_category_changes_totals_but_still_answers_by_name(
    card_payment: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world, me = card_payment, ("--as", "owner")

    def run(*argv: str) -> str:
        capsys.readouterr()
        assert main(list(argv)) == 0, capsys.readouterr().err
        return capsys.readouterr().out

    def decide(action: str) -> str:
        found = re.search(r"redoubt approve (\S+)", run("category", action, "Card payments", *me))
        assert found is not None
        card = run("proposals", *me)
        run("approve", found[1], *me)
        return card

    everything = "What was my total spending in December 2026?"
    refunds = "How much did I get in refunds in December 2026?"
    by_name = "How much did I spend on card payments in December 2026?"
    assert "-49.25" in run(
        "ask", everything, "--as", "owner"
    )  # 49.75 spent, less the 99.00 payment
    assert "99.00" in run("ask", refunds, "--as", "owner")

    card = decide("leave-out")
    assert "goes up by 99.00" in card and "1, 0.00 out, 99.00 in" in card
    out = run("ask", everything, "--as", "owner")
    assert "49.75" in out and "-49.25" not in out
    assert "left out of totals: Card payments" in out
    assert "99.00" not in run("ask", refunds, "--as", "owner")
    out = run("ask", by_name, "--as", "owner")
    assert "-99.00" in out and "counted here because you named it" in out

    assert "goes down by 99.00" in decide("count")
    out = run("ask", everything, "--as", "owner")
    assert "-49.25" in out and "left out" not in out
    logged = world.conn.execute(
        "select before, after from write_log where target_table = 'category'"
        " and before is not null order by id"
    ).fetchall()
    assert logged == [
        ({"in_totals": True}, {"in_totals": False}),
        ({"in_totals": False}, {"in_totals": True}),
    ]


LEAVE_OUT: dict[str, object] = {"category": "Card payments", "in_totals": False}


def propose_leaving_out(world: World) -> UUID:
    kind = "set_category_totals"
    return propose(world.conn, world.owner, world.traces, kind, LEAVE_OUT, "r", "test", 1)


def card(world: World, proposal: UUID) -> dict[str, str]:
    kind = KINDS["set_category_totals"]
    assert kind.describe is not None
    row = world.conn.execute("select payload from proposal where id = %s", (proposal,)).fetchone()
    assert row is not None
    return dict(kind.describe(world.conn, kind.payload_model.model_validate(row[0])))


def test_proposing_or_rejecting_leaves_totals_alone(card_payment: World) -> None:
    world = card_payment
    proposal = propose_leaving_out(world)
    assert in_totals(world)
    assert main(["reject", str(proposal), "--as", "owner"]) == 0
    assert in_totals(world)


def test_totals_settings_that_change_nothing_are_refused(card_payment: World) -> None:
    kind = "set_category_totals"
    message = card_payment.apply(kind, {"category": "Groceries", "in_totals": True})
    assert "already counted in totals" in message
    message = card_payment.apply(kind, {"category": "Nope", "in_totals": False})
    assert "no category named 'Nope'" in message
    with pytest.raises(ProposalError, match="never part of spending"):
        card_payment.apply(kind, {"category": "Income", "in_totals": False})


def test_a_viewer_cannot_leave_a_category_out(card_payment: World) -> None:
    world = card_payment
    with pytest.raises(ProposalError):
        propose(
            world.conn, world.viewer, world.traces, "set_category_totals", LEAVE_OUT, "r", "t", 1
        )
    proposal = propose_leaving_out(world)
    outcome = approve(world.conn, KINDS, proposal, world.viewer.id, world.traces)
    assert outcome.status == "refused"
    assert in_totals(world)


def spending(settings: DbSettings) -> int:
    with settings.connect("redoubt_ask") as conn:
        row = conn.execute("select (sum(spend) * 100)::int from ask.transactions").fetchone()
    assert row is not None
    return row[0]


def test_the_cards_numbers_are_what_approving_does(
    card_payment: World, built_settings: DbSettings
) -> None:
    """A paired transfer and a replaced pending row are in the category, and count for nothing."""
    world = card_payment
    world.conn.execute(
        "update txn set category_id = (select id from category where name = 'Card payments'),"
        " transfer_pair_id = case when norm_description = 'CORNER BAKERY' then gen_random_uuid()"
        " end, superseded_by = case when norm_description like 'FRESH MART #2%%' then %s::uuid end"
        " where norm_description in ('CORNER BAKERY', 'FRESH MART #2 TORONTO')",
        (world.txn("FRESH MART #1 TORONTO"),),
    )
    shown, before = card(world, propose_leaving_out(world)), spending(built_settings)
    assert shown["Transactions today"].startswith("1, ")
    world.apply("set_category_totals", LEAVE_OUT)
    assert spending(built_settings) - before == 9900
    assert shown["Spending, all dates"] == "goes up by 99.00"


def test_a_card_that_would_do_nothing_says_so(card_payment: World) -> None:
    world = card_payment
    second = propose_leaving_out(world)
    world.apply("set_category_totals", LEAVE_OUT)
    assert card(world, second) == {"Effect": "none: it is already left out of totals"}
    kind = KINDS["set_category_totals"]
    assert kind.describe is not None
    wrong_case = kind.payload_model.model_validate({**LEAVE_OUT, "category": "card payments"})
    assert "no category" in dict(kind.describe(world.conn, wrong_case))["Effect"]


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("How many card payments did I make in December 2026?", "1"),
        ("What was my average card payment in December 2026?", "99.00"),
        ("What was my biggest card payment in December 2026?", "99.00"),
        ("How many card payments over $50 in December 2026?", "1"),
        # Income stays income when it is named next to a left-out category.
        ("How much in refunds on card payments and income in December 2026?", "99.00"),
    ],
)
def test_questions_about_a_left_out_category(
    card_payment: World, capsys: pytest.CaptureFixture[str], question: str, answer: str
) -> None:
    world = card_payment
    bakery = world.txn("CORNER BAKERY")
    world.conn.execute("update txn set amount_cents = 100000 where id = %s", (bakery,))
    items = [{"txn": str(bakery), "was": None, "category": "Income"}]
    world.apply("set_category", {"items": items})
    world.apply("set_category_totals", LEAVE_OUT)
    capsys.readouterr()
    assert main(["ask", question, "--as", "owner"]) == 0
    out = capsys.readouterr().out
    assert re.search(rf"^\s*(?:MYSTERY SHOP\W+)?{re.escape(answer)}\s*$", out, re.MULTILINE), out
