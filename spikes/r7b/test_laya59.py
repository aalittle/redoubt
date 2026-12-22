"""Scoring for the #59 classifier spike. Each test fails if the code it covers is removed.

Run with: PYTHONPATH=spikes/r7b uv run pytest spikes/r7b/test_laya59.py --rootdir spikes/r7b
"""

from pathlib import Path
from typing import Any

import pytest
from holdout4_readings import EXPECTED
from laya59 import (
    KIND_OPTIONS,
    KNOWN,
    START_RESPONSE,
    expected_holdout,
    prompt_ids,
    reading_from,
    score,
)
from route57 import KIND_PROMPT, KINDS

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


def test_median_split_puts_each_answer_in_one_half() -> None:
    rows = [row("total", "total", {"confidence": c}, {}) for c in (0.1, 0.2, 0.3, 0.9)]
    s = score(rows)
    assert s["confidence_median"] == 0.25
    assert s["kind_right_above_median_confidence"] == [2, 2]
    assert s["kind_right_at_or_below_median_confidence"] == [2, 2]


def test_answers_tied_at_the_median_go_to_the_lower_half() -> None:
    rows = [row("total", "total", {"confidence": c}, {}) for c in (0.1, 0.5, 0.5, 0.9)]
    s = score(rows)
    assert s["kind_right_above_median_confidence"] == [1, 1]
    assert s["kind_right_at_or_below_median_confidence"] == [3, 3]


def test_status_threshold_is_strict_and_ties_go_to_posted() -> None:
    assert reading_from("total", 0.9, p(posted_only=0.5))["status"] is None
    assert reading_from("total", 0.9, p(posted_only=0.7, pending_only=0.7))["status"] == "posted"


def test_wrong_status_is_neither_caught_nor_a_false_reading() -> None:
    s = score([row("total", "total", {"status": "pending"}, {"status": "posted"})])
    assert s["qualifier_false_readings"] == 0


MODEL_DIR = Path.home() / ".redoubt" / "models" / "c4ai-command-r7b-12-2024-4bit"


@pytest.mark.skipif(not MODEL_DIR.exists(), reason="needs the R7B tokenizer")
def test_r7b_prompt_matches_the_57_prompt_with_one_bos_and_one_reply_opener() -> None:
    from measure import Runner
    from mlx_lm.tokenizer_utils import load as load_tokenizer

    tokenizer = load_tokenizer(MODEL_DIR)
    ids = prompt_ids(tokenizer, KIND_PROMPT, "Question: How much on dining?")
    bos = tokenizer.bos_token_id
    start = tokenizer.convert_tokens_to_ids(START_RESPONSE)
    assert ids[0] == bos and ids.count(bos) == 1
    assert ids[-1] == start and ids.count(start) == 1

    # The text #57's Runner sent to the model, before R7B wrote its reply opener.
    sent: list[str] = []

    class Spy(Runner):
        def generate(self, messages, prefill="", max_tokens=300, tools=True):  # type: ignore[override]
            from measure import v2_to_template

            t = v2_to_template(messages, [])
            sent.append(
                self.tokenizer.apply_chat_template(
                    t.messages,
                    tools=None,
                    chat_template="tool_use",
                    add_generation_prompt=True,
                    tokenize=False,
                )
            )
            return {"raw": ""}

    from measure57 import label_kind

    label_kind(Spy(None, tokenizer), "How much on dining?")
    expected = sent[0] if sent[0].endswith(START_RESPONSE) else sent[0] + START_RESPONSE
    bos_text = tokenizer.bos_token
    assert tokenizer.decode(ids).removeprefix(bos_text) == expected.removeprefix(bos_text)
