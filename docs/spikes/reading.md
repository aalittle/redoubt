# Showing the reading: held-out results (issue #66)

Scored against PRD metric 2 as drafted in #65. Raw results: `reading-results-holdout5.json` (the frozen reader) and `reading-results-holdout5-post-review.json` (the reader after the fresh review's fixes, same questions).

## Result

**Two of three gates pass. Gate 2 misses by 2.**

| Gate | Needs | Got | Pass |
|---|---|---|---|
| 1. Silent wrong answers | 0 | 0 | Yes |
| 2. Correct after at most one one-field correction | 36 of 40 (90%) | 34 of 40 | No |
| 3. Correct first time, against R7B writing SQL alone | at least R7B's 23 | 29 | Yes |

The headline is the wrong answers, not the correct ones. On the same 40 questions, R7B alone (the frozen #18 setup) gave **17 wrong answers, every one a clean number with nothing to flag it**. The reader gave 4 wrong answers, and in each the reading on screen differed from what the question asked.

| 40 new questions | Correct first time | Wrong | Declined | Correct after one correction |
|---|---|---|---|---|
| R7B writes SQL alone (#18 setup) | 23 | 17 | 0 | not possible |
| Reading in code, SQL from the reading | 29 | 4 (all with a visibly wrong reading) | 7 | 34 |
| Everyday questions (28) | 24 | | | 27 |
| Hard questions (12) | 5 | | | 7 |

## What missed gate 2

Six questions were not correct after one correction:

- **Four the reading can't express, by design** (gold kind "outside"): two comparisons ("dining or groceries", "how much more in July than August"), a percentage, and "which store most often" (ranked by visits, not money). All four were declined, not answered. With 4 of 40 outside the reading, 36 was the most it could get, so gate 2 needed every other question right.
- **Two read wrong in two fields**, which the metric does not let one correction fix:
  - "Excluding rent, what was our biggest spending category in Q3?" read "biggest" as the single biggest purchase, not the biggest category. Kind and group_by both wrong, both visible.
  - "leave out groceries and dining" left out groceries and read dining as included: the exclusion stops at "and". Visible as "categories: Dining", "excluded_categories: Groceries".

## The corrections that worked

Five questions needed one correction: two "the Visa" (the account is "Travel Visa", and the reader matches account names whole), one misspelled "restaraunts", one "since June" read as June only, and one "each quarter this year" that declined because it named nothing to filter on, which a confirming correction answered. Each is a field a person can see is wrong or empty.

## How it was run

- 40 questions written blind by a separate agent with gold SQL, an independent Python check for each (`check_gold5.py`, all 40 pass), and a gold reading per question, committed (64bc2ff) before the reader existed on the branch.
- The reader (`examples/household_finance/reading.py`, the production code) was tuned on the 118 known questions only (QUESTIONS and HOLDOUT to HOLDOUT4): 87 correct, 5 wrong, 26 declined at the freeze. Frozen in 2a2b40a, then run once.
- Scoring rules were written in `measure_reading.py`'s docstring before the run.
- A fresh review of the code found bugs after the freeze (a month range across new year read as all dates, among others). They were fixed, and the fixed reader was scored on the same questions as a disclosed second run: identical on all 40.

## Limits

- **The bar was not confirmed by the owner before the run.** The metric is a draft in #65, written the same night. The method calls for the owner to confirm first; that did not happen.
- The gold readings were labelled by the same agent that wrote the questions, with no second labeller. Gate 1 and the corrections depend on them.
- "Caught" assumes a person reads every line of the reading and notices the wrong one. Nothing measured that.
- The reader's word rules overfit their tuning set, as #57 found. 40 questions is a small sample: 34 against 36 is within noise of passing or failing by more.
- The R7B number is the #18 setup unchanged. A better prompt might do better; spikes #18 to #57 suggest not by much.
