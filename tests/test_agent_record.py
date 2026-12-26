"""The Agent screen's facts: how suggestions turned out, rules, limits, and saved tests."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from household_finance.categorize import (
    approve_above,
    correct,
    pending_suggestions,
    propose,
    reject_suggestions,
    run_job,
)
from household_finance.kinds import KINDS, RemoveRule, describe_remove_rule
from household_finance.record import FinanceRecord, stored_rules, tallies
from household_finance.screens import RemoveRuleForm, TotalsForm
from test_categorize import World
from test_categorize import world as old_world  # noqa: F401 -- a fixture is used by name

from redoubt.api.agent import agent_json, latest_tests, limits
from redoubt.approvals import approve
from redoubt.surface import Record, Source, SurfaceError, Tally

NOV, DEC = datetime(2026, 11, 15, tzinfo=UTC), datetime(2026, 12, 15, tzinfo=UTC)


def test_each_way_of_suggesting_is_counted_apart_by_month() -> None:
    found = tallies(
        [
            ("model", "approved", True, NOV),
            ("model", "approved", False, NOV),  # another category was chosen since
            ("model", "corrected", False, DEC),
            ("model", "rejected", False, DEC),
            ("rule", "approved", True, DEC),
        ]
    )
    assert found == [
        Source("Your rules", [Tally("December 2026", 1, 0, 0)]),
        Source(
            "The local model's guesses",
            [Tally("November 2026", 1, 1, 0), Tally("December 2026", 0, 1, 1)],
        ),
    ]


def saved(folder: Path, name: str, started: str, **changed: object) -> None:
    score = {"suite": "s", "measures": "m", "result": "1", "goal": "0", "passed": False}
    body = {"started": started, "machine": "M", "model": None, "scores": [score], "data": {}}
    (folder / name).write_text(json.dumps({**body, **changed}))


def test_the_newest_saved_result_is_shown_by_the_time_inside_it(tmp_path: Path) -> None:
    saved(tmp_path, "z.json", "2026-12-01T00:00:00+00:00")
    saved(tmp_path, "a.json", "2026-12-20T00:00:00+00:00")
    found = latest_tests(tmp_path)
    assert found["latest"]["started"].startswith("2026-12-20") and found["unread"] == 0
    assert "data" not in found["latest"]


def test_a_result_that_can_not_be_read_is_mentioned(tmp_path: Path) -> None:
    saved(tmp_path, "good.json", "2026-12-01T00:00:00+00:00")
    saved(tmp_path, "no_zone.json", "2026-12-02T00:00:00")
    saved(tmp_path, "no_scores.json", "2026-12-02T00:00:00+00:00", scores=None)
    (tmp_path / "cut.json").write_text('{"started": ')
    (tmp_path / "deep.json").write_text("[" * 100_000)
    found = latest_tests(tmp_path)
    assert found["latest"]["started"].startswith("2026-12-01") and found["unread"] == 4
    nothing = {"latest": None, "unread": 0}
    assert latest_tests(tmp_path / "missing") == latest_tests(None) == nothing


# --- against Postgres ---


@pytest.fixture
def world(old_world: World) -> Iterator[World]:  # noqa: F811
    yield old_world


def rule_and_suggestions(world: World) -> None:
    world.apply("add_category", {"names": ["A", "B"]}, 2)
    world.rule("FRESH", "A")
    run_job(world.conn, world.owner, world.traces)


def remove(world: World, label: str) -> str:
    draft = RemoveRuleForm().draft(world.conn, {"rule": label})
    proposal = propose(
        world.conn, world.owner, world.traces, draft.kind, draft.payload, "r", "test", 1
    )
    return approve(world.conn, KINDS, proposal, world.owner.id, world.traces).message


def test_a_suggestion_changed_after_it_was_approved_was_not_right(world: World) -> None:
    rule_and_suggestions(world)
    approve_above(world.conn, world.owner, world.traces, 0.5)
    (source,) = FinanceRecord().read(world.conn).sources
    assert [(m.kept, m.changed, m.dropped) for m in source.months] == [(2, 0, 0)]
    txn = world.txn("FRESH MART #1 TORONTO")
    correct(world.conn, world.owner, world.traces, [txn], "B", seen="A")
    record = FinanceRecord().read(world.conn)
    assert [(m.kept, m.changed, m.dropped) for m in record.sources[0].months] == [(1, 1, 0)]
    assert "you kept 1 of its suggestions" in record.taught[0].detail


def test_a_rejected_suggestion_counts_and_a_waiting_one_does_not(world: World) -> None:
    rule_and_suggestions(world)
    assert FinanceRecord().read(world.conn).sources == []
    one = pending_suggestions(world.conn)[0].txn
    reject_suggestions(world.conn, world.owner, world.traces, [one])
    (source,) = FinanceRecord().read(world.conn).sources
    assert [(m.kept, m.changed, m.dropped) for m in source.months] == [(0, 0, 1)]


def test_a_rule_is_removed_only_by_an_approval_and_what_it_filed_stays(world: World) -> None:
    rule_and_suggestions(world)
    one, two = pending_suggestions(world.conn)
    items = [{"txn": str(one.txn), "was": None, "category": "A"}]
    world.apply("set_category", {"items": items})
    (rule,) = stored_rules(world.conn)
    draft = RemoveRuleForm().draft(world.conn, {"rule": rule.label})
    proposal = propose(
        world.conn, world.owner, world.traces, draft.kind, draft.payload, "r", "test", 1
    )
    # Only proposed so far.
    assert [s.txn for s in pending_suggestions(world.conn)] == [two.txn]
    assert run_job(world.conn, world.owner, world.traces).suggested == 1
    card = dict(describe_remove_rule(world.conn, RemoveRule.model_validate(draft.payload)))
    assert card["Waiting suggestions dropped"] == "1"
    assert card["Already filed by it"].startswith("1 transaction")

    assert approve(world.conn, KINDS, proposal, world.owner.id, world.traces).status == "done"
    assert stored_rules(world.conn) == [] and pending_suggestions(world.conn) == []
    assert world.categories() == {one.description: ("A", "rule")}
    assert run_job(world.conn, world.owner, world.traces).suggested == 0
    logged = world.conn.execute(
        "select before ->> 'pattern', after ->> 'removed' from write_log"
        " where target_table = 'rule' and before is not null"
    ).fetchall()
    assert logged == [("FRESH", "true")]
    # Its record is still there, and the same rule can be added again.
    assert FinanceRecord().read(world.conn).sources[0].months[0].kept == 1
    assert world.rule("FRESH", "B") == "applied"
    assert "already a rule" in world.rule("FRESH", "A")


def test_a_rule_that_is_not_the_one_shown_is_not_removed(world: World) -> None:
    rule_and_suggestions(world)
    (rule,) = stored_rules(world.conn)
    payload = {"rule": rule.id, "pattern": "OTHER", "match": "contains", "category": "A"}
    assert "not in use" in world.apply("remove_rule", payload)
    assert len(stored_rules(world.conn)) == 1
    remove(world, rule.label)
    with pytest.raises(SurfaceError, match="not in use"):
        remove(world, rule.label)
    assert RemoveRuleForm().fields(world.conn) == []


def test_the_cloud_limit_says_what_is_true_now(world: World) -> None:
    def cloud() -> str:
        return dict(limits(world.conn, world.owner.id))["Use a cloud model"]

    assert "real data never goes to one" in cloud()  # a bank file made this household
    shown = agent_json(world.conn, Record(limits=[("Fly", "Never")]), world.owner.id, None)
    assert shown["limits"][-1] == {"what": "Fly", "allowed": "Never"} and len(shown["limits"]) == 4


def test_a_category_left_out_of_totals_is_listed_with_its_way_back(world: World) -> None:
    world.apply("add_category", {"names": ["Card payments", "Food"]}, 2)
    world.apply("set_category_totals", {"category": "Card payments", "in_totals": False}, 1)
    (taught,) = FinanceRecord().read(world.conn).taught
    assert taught.label == "Card payments" and taught.form == TotalsForm.name
    assert taught.under == "Categories left out of totals"
    back = TotalsForm().draft(world.conn, taught.values)
    world.apply(back.kind, dict(back.payload), back.affected_rows)
    assert FinanceRecord().read(world.conn).taught == []


def test_what_was_taught_comes_in_groups_that_do_not_repeat(world: World) -> None:
    rule_and_suggestions(world)
    world.apply("set_category_totals", {"category": "B", "in_totals": False}, 1)
    world.rule("OTHER", "A")
    under = [one.under for one in FinanceRecord().read(world.conn).taught]
    assert under == ["Rules", "Rules", "Categories left out of totals"]
