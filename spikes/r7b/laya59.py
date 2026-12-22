# ruff: noqa: E501
"""Spike (issue #59): does Laya read the kind of answer and the qualifiers better than rules or R7B?

Two arms, same options and wording:
  laya  Laya typed-decisions (local ModernBERT encoder), one "choice" question for the kind of
        answer and one "noul" (probability true) question per qualifier.
  r7b   Command R7B scoring each option by likelihood instead of writing prose, so its answer is
        always one of the options.

Run (from the worktree root):
  HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONPATH=spikes/r7b uv run --with torch==2.16.0 \
      python spikes/r7b/laya59.py laya|r7b tune|final

tune scores the 42 known questions against KNOWN below; final scores the 40 held-out questions
against holdout4_readings.EXPECTED and writes docs/spikes/r7b-results-6-laya-<arm>.json.
"""

import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

from route57 import KIND_PROMPT, KINDS

LAYA_DIR = Path.home() / ".redoubt" / "models" / "laya"
LAYA_REVISION = "ed6524f5ce8961e6b8dbd25004fa9b8ac8e80ec5"
ROOT = Path(__file__).resolve().parents[2]
THRESHOLD = 0.5  # a qualifier counts as read when its probability is above this

# Frozen wording. Written against the 42 known questions only.
KIND_INSTRUCTIONS = (
    "The `question` is someone asking about their own household spending. "
    "What kind of answer does it want?"
)
# The #57 descriptions. Longer descriptions were tried once on the 42 known questions and scored
# worse (24 against 27), so these stay; they are also exactly what R7B saw in #57.
KIND_OPTIONS: dict[str, str] = dict(KINDS)
QUALIFIERS: dict[str, str] = {
    "posted_only": "Does the `question` say to count only posted charges, leaving pending ones out?",
    "pending_only": "Does the `question` ask only about charges that are still pending?",
    "leaves_out": "Does the `question` say to leave a category of spending out, such as rent?",
}

# Expected readings for the 42 known questions (tuning only), same scheme as holdout4_readings.
KNOWN: dict[int, dict[str, Any]] = {
    1: {"kind": "total"},
    2: {"kind": "total"},
    3: {"kind": "count"},
    4: {"kind": "largest_item", "leaves_out": True},
    5: {"kind": "largest_group"},
    6: {"kind": "average_item"},
    7: {"kind": "total"},
    8: {"kind": "total"},
    9: {"kind": "total"},
    10: {"kind": "total"},
    11: {"kind": "per_period"},
    12: {"kind": "top_n"},
    13: {"kind": "count", "status": "pending"},
    14: {"kind": "largest_period"},
    15: {"kind": "count"},
    16: {"kind": "total"},
    17: {"kind": "average_item"},
    18: {"kind": "total"},
    19: {"kind": "per_period"},
    20: {"kind": "count"},
    101: {"kind": "total"},
    102: {"kind": "total"},
    103: {"kind": "largest_group", "leaves_out": True},
    104: {"kind": "smallest_item"},
    105: {"kind": "count"},
    106: {"kind": "per_group"},
    107: {"kind": "total"},
    108: {"kind": "total"},
    109: {"kind": "largest_period"},
    110: {"kind": "total"},
    201: {"kind": "total"},
    202: {"kind": "count"},
    203: {"kind": "average_item"},
    204: {"kind": "compare"},
    205: {"kind": "top_n"},
    206: {"kind": "total"},
    207: {"kind": "compare"},
    208: {"kind": "other"},
    209: {"kind": "largest_item"},
    210: {"kind": "compare"},
    211: {"kind": "average_period", "leaves_out": True},
    212: {"kind": "other"},
}


def expected_known(qid: int) -> dict[str, Any]:
    e = KNOWN[qid]
    return {"kind": e["kind"], "status": e.get("status"), "leaves_out": e.get("leaves_out", False)}


def expected_holdout(e: dict[str, Any]) -> dict[str, Any]:
    return {"kind": e["kind"], "status": e["status"], "leaves_out": bool(e["excluded_categories"])}


def reading_from(kind: str, confidence: float, p: dict[str, float]) -> dict[str, Any]:
    """Turn the model's answers into a reading. Status goes to the likelier of posted or pending,
    and only when that probability is above THRESHOLD."""
    status = None
    if max(p["posted_only"], p["pending_only"]) > THRESHOLD:
        status = "posted" if p["posted_only"] >= p["pending_only"] else "pending"
    return {
        "kind": kind,
        "confidence": confidence,
        "status": status,
        "leaves_out": p["leaves_out"] > THRESHOLD,
        "p": p,
    }


def score(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """rows: [{"id", "got": reading, "want": expected}]. Qualifiers count only where present;
    a reading of a qualifier that is not there is a false reading."""
    kind_right = [r for r in rows if r["got"]["kind"] == r["want"]["kind"]]
    present = caught = false = 0
    for r in rows:
        got, want = r["got"], r["want"]
        if want["status"] is not None:
            present += 1
            caught += got["status"] == want["status"]
        elif got["status"] is not None:
            false += 1
        if want["leaves_out"]:
            present += 1
            caught += got["leaves_out"]
        elif got["leaves_out"]:
            false += 1
    confidences = [r["got"]["confidence"] for r in rows]
    cut = statistics.median(confidences) if confidences else 0.0
    high = [r for r in rows if r["got"]["confidence"] > cut]
    low = [r for r in rows if r["got"]["confidence"] <= cut]
    return {
        "questions": len(rows),
        "kind_right": len(kind_right),
        "qualifiers_present": present,
        "qualifiers_caught": caught,
        "qualifier_false_readings": false,
        "confidence_median": cut,
        "kind_right_above_median_confidence": [
            sum(r["got"]["kind"] == r["want"]["kind"] for r in high),
            len(high),
        ],
        "kind_right_at_or_below_median_confidence": [
            sum(r["got"]["kind"] == r["want"]["kind"] for r in low),
            len(low),
        ],
    }


class Laya:
    def __init__(self) -> None:
        sys.path.insert(0, str(LAYA_DIR))
        from rl_agent_api import RLAgent  # type: ignore[import-not-found]

        self.agent = RLAgent(str(LAYA_DIR / "typed-decisions"))
        self.questions: dict[str, Any] = {
            "kind": {"type": "choice", "instructions": KIND_INSTRUCTIONS, "criteria": KIND_OPTIONS},
            **{k: {"type": "noul", "instructions": v} for k, v in QUALIFIERS.items()},
        }

    def read(self, text: str) -> dict[str, Any]:
        a = self.agent.system_one({"question": text}, self.questions)["answers"]
        p = {k: float(a[k]["noul"]) for k in QUALIFIERS}
        return reading_from(a["kind"]["choice"], float(a["kind"]["confidence"]), p)


START_RESPONSE = "<|START_RESPONSE|>"


def prompt_ids(tokenizer: Any, system: str, user: str) -> list[int]:
    """The prompt exactly as #57's measure.Runner.generate built it for the kind label (the
    tool_use template, no tools), encoded the way mlx_lm's stream_generate encodes a string
    (adding BOS unless the text already starts with it), then the reply opener R7B always
    produced first. The options are scored as what follows it."""
    from measure import v2_to_template

    from redoubt.messages import SystemMessage, UserMessage

    template_input = v2_to_template([SystemMessage(content=system), UserMessage(content=user)], [])
    text = tokenizer.apply_chat_template(
        template_input.messages,
        tools=None,
        chat_template="tool_use",
        add_generation_prompt=True,
        tokenize=False,
    )
    if not text.endswith(START_RESPONSE):
        text += START_RESPONSE
    bos = tokenizer.bos_token
    return tokenizer.encode(text, add_special_tokens=bos is None or not text.startswith(bos))


class R7BScorer:
    """Scores each option's text as R7B's whole reply; the likeliest option wins."""

    def __init__(self) -> None:
        from measure import MODEL_DIR
        from mlx_lm import load

        self.model, self.tokenizer = load(str(MODEL_DIR))
        self.biases: dict[str, float] = {}

    def _prompt(self, system: str, user: str) -> list[int]:
        return prompt_ids(self.tokenizer, system, user)

    def _logprobs(self, prompt: list[int], options: list[str]) -> list[float]:
        import mlx.core as mx

        out = []
        for option in options:
            cont = self.tokenizer.encode(option + "<|END_RESPONSE|>", add_special_tokens=False)
            ids = mx.array([prompt + cont])
            logits = self.model(ids)[0, len(prompt) - 1 : -1]
            logp = logits - mx.logsumexp(logits, axis=-1, keepdims=True)
            out.append(float(mx.sum(logp[mx.arange(len(cont)), mx.array(cont)])))
        return out

    def _yes_minus_no(self, key: str, text: str) -> float:
        q = QUALIFIERS[key].replace("`question`", "question")
        yes, no = self._logprobs(
            self._prompt("Reply with yes or no and nothing else.", f"{q}\nQuestion: {text}"),
            ["yes", "no"],
        )
        return yes - no

    def _bias(self, key: str) -> float:
        """Contextual calibration (Zhao et al., 2021): the model's lean towards "yes" on a
        content-free question, subtracted so that lean alone cannot read as a qualifier."""
        if key not in self.biases:
            self.biases[key] = self._yes_minus_no(key, "N/A")
        return self.biases[key]

    def read(self, text: str) -> dict[str, Any]:
        import math

        lp = self._logprobs(self._prompt(KIND_PROMPT, f"Question: {text}"), list(KIND_OPTIONS))
        top = max(lp)
        probs = [math.exp(x - top) for x in lp]
        best = lp.index(top)
        p: dict[str, float] = {}
        for key in QUALIFIERS:
            yes_minus_no = self._yes_minus_no(key, text) - self._bias(key)
            p[key] = 1 / (1 + math.exp(-yes_minus_no))
        return reading_from(list(KIND_OPTIONS)[best], probs[best] / sum(probs), p)


def main() -> int:
    arm, mode = sys.argv[1], sys.argv[2]
    if mode == "tune":
        from holdout import HOLDOUT
        from holdout2 import HOLDOUT2
        from questions import QUESTIONS

        items = [(q.id, q.text, expected_known(q.id)) for q in [*QUESTIONS, *HOLDOUT, *HOLDOUT2]]
    else:
        from holdout4 import HOLDOUT4
        from holdout4_readings import EXPECTED

        items = [(q.id, q.text, expected_holdout(EXPECTED[q.id])) for q in HOLDOUT4]
    reader = Laya() if arm == "laya" else R7BScorer()
    rows, seconds = [], []
    for qid, text, want in items:
        start = time.perf_counter()
        got = reader.read(text)
        seconds.append(time.perf_counter() - start)
        rows.append({"id": qid, "text": text, "got": got, "want": want})
        mark = "ok " if got["kind"] == want["kind"] else "BAD"
        print(
            f"Q{qid} {mark} kind={got['kind']} want={want['kind']} conf={got['confidence']:.3f} "
            f"status={got['status']}/{want['status']} out={got['leaves_out']}/{want['leaves_out']}"
        )
    summary = {
        **score(rows),
        "median_seconds": statistics.median(seconds),
        "arm": arm,
        "mode": mode,
    }
    if arm == "laya":
        summary["laya_revision"] = LAYA_REVISION
    print(json.dumps(summary, indent=2))
    if mode == "final":
        path = ROOT / "docs" / "spikes" / f"r7b-results-6-laya-{arm}.json"
        path.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2) + "\n")
        print("wrote", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
