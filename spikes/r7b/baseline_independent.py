"""Spike (issue #21): run the frozen free-form SQL prompt from #18 on the independent questions.

A baseline, so the structured tool has something fair to be compared with. measure.py is
unchanged since it was frozen in e52fc3d, and it was never tuned on these questions.
"""

import json
import os
import sys
from pathlib import Path
from typing import Any

from holdout2 import HOLDOUT2
from measure import MODEL_DIR, Runner, run_question, summarize
from mlx_lm import load
from spike_db import rebuild

OUTPUT = Path(__file__).resolve().parents[2] / "docs" / "spikes" / "r7b-results-3-sql-baseline.json"


def main() -> int:
    assert os.environ.get("HF_HUB_OFFLINE") == "1"
    conninfo = rebuild()
    model, tokenizer = load(str(MODEL_DIR))
    runner = Runner(model, tokenizer)
    rows: list[dict[str, Any]] = []
    for question in HOLDOUT2:
        rows.append(run_question(runner, conninfo, question, "no_thinking"))
    OUTPUT.write_text(
        json.dumps({"summary": summarize(rows), "rows": rows}, indent=2, default=str) + "\n"
    )
    print(json.dumps(summarize(rows), indent=2))
    for row in rows:
        first = row.get("first_try", {})
        print(f"Q{row['id']}", "OK" if first.get("loose") else "NO", "ran", first.get("ran"))
        print("    ", json.dumps(row.get("sql", ""))[:260])
    return 0


if __name__ == "__main__":
    sys.exit(main())
