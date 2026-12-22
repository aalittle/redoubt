"""Spike (held-out set 5): each HOLDOUT5 gold SQL answer must equal an independent Python check."""

import sys

from data import build_rows
from holdout5 import HOLDOUT5, TAGS
from scoring import normalize
from spike_db import rebuild, run_query


def main() -> int:
    rows = build_rows()
    conninfo = rebuild(rows)
    print(f"{len(rows)} rows loaded")
    failures = 0
    assert sorted(TAGS) == sorted(q.id for q in HOLDOUT5), "every question needs a tag"
    print("tags:", {t: list(TAGS.values()).count(t) for t in set(TAGS.values())})
    for q in HOLDOUT5:
        _, gold = run_query(conninfo, q.gold_sql)
        by_sql = sorted(tuple(normalize(c, False) for c in row) for row in gold)
        by_python = sorted(tuple(normalize(c, False) for c in row) for row in q.check(rows))
        ok = bool(by_sql) and by_sql == by_python
        failures += not ok
        print(f"{'ok ' if ok else 'BAD'} Q{q.id:<3} sql={by_sql} python={by_python}")
    print(f"failures: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
