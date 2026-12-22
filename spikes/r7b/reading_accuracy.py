"""Spike (issue #57): how often each part of the reading was right on the held-out questions.

The expected readings (holdout4_readings.py) were written by a separate agent that saw only the
questions, their gold SQL and the data, never the reader. The code reading is deterministic, so
it is recomputed here; the kind label is taken from the final run's JSON, as it came from R7B
whenever no word rule fired.
"""

import json
import sys
from datetime import date
from pathlib import Path

from holdout4 import HOLDOUT4
from holdout4_readings import EXPECTED
from pack_vocab import vocabulary
from reading import read_question
from route57 import kind_from_words, parse_kind
from spike_db import rebuild

TODAY = date(2026, 11, 2)
RESULTS = Path(__file__).resolve().parents[2] / "docs" / "spikes" / "r7b-results-5-reading.json"


def main() -> int:
    vocab = vocabulary(rebuild())
    run = {r["id"]: r for r in json.loads(RESULTS.read_text())["new"]["rows"]}
    parts = ("kind", "categories", "merchants", "months", "status", "excluded_categories")
    right = dict.fromkeys(parts, 0)
    kind_by_source = {"rule": [0, 0], "r7b": [0, 0]}
    misses: list[str] = []
    for q in HOLDOUT4:
        reading = read_question(q.text, vocab, TODAY)
        raw = run[q.id]["kind_raw"]
        source = "rule" if raw == "rule" else "r7b"
        kind = kind_from_words(q.text) if source == "rule" else parse_kind(raw)
        got = {
            "kind": kind,
            "categories": sorted(reading.categories),
            "merchants": sorted(reading.merchants),
            "months": reading.months,
            "status": reading.status,
            "excluded_categories": sorted(reading.excluded_categories),
        }
        want = EXPECTED[q.id]
        for part in parts:
            expected = want[part]
            if isinstance(expected, list) and part != "months":
                expected = sorted(expected)
            if got[part] == expected:
                right[part] += 1
            else:
                misses.append(f"Q{q.id} {part}: read {got[part]!r}, expected {expected!r}")
        kind_by_source[source][1] += 1
        kind_by_source[source][0] += got["kind"] == want["kind"]
        whole = all(
            got[p] == (sorted(want[p]) if isinstance(want[p], list) and p != "months" else want[p])
            for p in parts
        )
        right.setdefault("whole_reading", 0)
        right["whole_reading"] += whole
    print(
        json.dumps(
            {
                "questions": len(HOLDOUT4),
                "right": right,
                "kind_by_source": {
                    s: {"right": r, "of": n} for s, (r, n) in kind_by_source.items()
                },
            },
            indent=2,
        )
    )
    print("\n".join(misses))
    return 0


if __name__ == "__main__":
    sys.exit(main())
