"""Scoring for the #59 classifier spike. Each test fails if the code it covers is removed.

Run with: PYTHONPATH=spikes/r7b uv run pytest spikes/r7b/test_laya59.py --rootdir spikes/r7b
"""

from typing import Any

from holdout4_readings import EXPECTED
from laya59 import KIND_OPTIONS, KNOWN, expected_holdout, reading_from, score
from route57 import KINDS

LOW = {"posted_only": 0.1, "pending_only": 0.1, "leaves_out": 0.1}


def p(**high: float) -> dict[str, float]:
    return {**LOW, **high}


def test_no_qualifier_when_all_probabilities_are_low() -> None:
    r = reading_from("total", 0.9, p())
    assert r["status"] is None and r["leaves_out"] is False


def test_status_goes_to_the_likelier_of_posted_and_pending() -> None:
    assert reading_from("total", 0.9, p(posted_only=0.8))["status"] == "posted"
    assert reading_from("total", 0.9, p(pending_only=0.8))["status"] == "pending"
    assert reading_from("total", 0.9, p(posted_only=0.6, pending_only=0.9))["status"] == "pending"


def test_leaves_out_needs_probability_above_the_threshold() -> None:
    assert reading_from("total", 0.9, p(leaves_out=0.51))["leaves_out"] is True
    assert reading_from("total", 0.9, p(leaves_out=0.5))["leaves_out"] is False


def row(kind: str, want_kind: str, got: dict[str, Any], want: dict[str, Any]) -> dict[str, Any]:
    return {
        "got": {"kind": kind, "confidence": 0.5, "status": None, "leaves_out": False, **got},
        "want": {"kind": want_kind, "status": None, "leaves_out": False, **want},
    }


def test_kind_is_scored_exactly() -> None:
    s = score([row("total", "total", {}, {}), row("count", "total", {}, {})])
    assert s["kind_right"] == 1


def test_qualifiers_count_only_where_present() -> None:
    s = score(
        [
            row("total", "total", {"status": "posted"}, {"status": "posted"}),
            row("total", "total", {}, {"status": "posted"}),
            row("total", "total", {"leaves_out": True}, {"leaves_out": True}),
            row("total", "total", {}, {}),
        ]
    )
    assert (s["qualifiers_present"], s["qualifiers_caught"]) == (3, 2)
    assert s["qualifier_false_readings"] == 0


def test_a_qualifier_read_where_none_exists_is_a_false_reading() -> None:
    s = score(
        [
            row("total", "total", {"status": "pending"}, {}),
            row("total", "total", {"leaves_out": True}, {}),
        ]
    )
    assert s["qualifier_false_readings"] == 2
    assert s["qualifiers_present"] == 0


def test_wrong_status_is_not_caught() -> None:
    s = score([row("total", "total", {"status": "pending"}, {"status": "posted"})])
    assert (s["qualifiers_present"], s["qualifiers_caught"]) == (1, 0)


def test_held_out_expectations_map_left_out_categories_to_a_flag() -> None:
    wants = [expected_holdout(e) for e in EXPECTED.values()]
    assert sum(w["leaves_out"] for w in wants) == 2
    assert sum(w["status"] is not None for w in wants) == 5


def test_options_and_labels_use_the_same_kinds() -> None:
    assert set(KIND_OPTIONS) == set(KINDS)
    assert {e["kind"] for e in KNOWN.values()} <= set(KINDS)
    assert {e["kind"] for e in EXPECTED.values()} <= set(KINDS)
