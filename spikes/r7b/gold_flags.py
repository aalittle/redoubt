"""Spike (issue #26): run every gold query through the checker. Any flag is a false alarm.

For the 42 known questions, flagged ids are printed. For the held-out set, only the count, so it
cannot steer tuning; the final write-up reports the ids.
"""

import sys

from holdout import HOLDOUT
from holdout2 import HOLDOUT2
from holdout3 import HOLDOUT3
from questions import QUESTIONS
from sql_checker import check


def main() -> int:
    known = [*QUESTIONS, *HOLDOUT, *HOLDOUT2]
    known_flagged = [(q.id, check(q.gold_sql)) for q in known if check(q.gold_sql)]
    held_flagged = [q.id for q in HOLDOUT3 if check(q.gold_sql)]
    print(f"known: {len(known_flagged)} of {len(known)} gold queries flagged")
    for qid, flags in known_flagged:
        print(f"  Q{qid}: {[f.rule for f in flags]}")
    print(f"held-out: {len(held_flagged)} of {len(HOLDOUT3)} gold queries flagged")
    if "--ids" in sys.argv:
        print(f"  {held_flagged}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
