# ADR 0034: One purchase can be left out of every total, and each total says so

Status: proposed. ADR 0060 allows splitting a purchase between categories, which this one rejected.

## Context

A category can be left out of totals (ADR 0016). One purchase can't. A laptop bought for work, or a dinner that friends paid back in cash, makes a month look heavy, and filing it under a category that is left out would make that category wrong instead.

A total that is quietly missing a purchase is worse than a heavy one. So the hard part is saying it everywhere.

## Decision

- **`txn` has a column `in_totals`**, true unless a person changes it. `spend` in `ask.transactions` is 0 where it is false, so Home, Year, Ask and SQL written by a model all follow with no rule of their own.
- **It changes only through an approved proposal** (`set_purchase_totals`). The card names the purchase and how much its month changes.
- **Each total says what it doesn't count**, such as "Without 1 purchase you left out, $99.00 in all". The view shows which rows are left out (`left_out`). They are read with the names of categories and stores, and matched against each reading's own conditions in code. If they can't be read, questions are declined, as when the setting for categories can't be.
- **The purchase keeps its category**, and is still listed where rows are listed as left out.
- **The way back is on Home.** A tile counts everything left out, from any date, and each row there has **Count it again**.
- **A pending purchase is refused.** Its posted version is another row, and would be counted without a word.
- **A question may offer one change on each of its rows** (`RowAction`). It names one of the pack's forms and the column that says which row. The harness doesn't know what the change is.

## Rejected

- **Splitting a purchase** into a part that counts and a part that doesn't. It would need two rows for one line of the bank's, and every check against the bank would then fail.
- **Deleting the row.** The next import would bring it back, and the record would be gone.
- **A note of the count from a second query for each total.** Two queries can disagree, and there is no need: only a few rows are ever left out.
- **Leaving out its refund too.** The two are matched by guess. The card says that a refund still counts.

## Consequences

- A purchase that is left out is not looked at for odd charges either, because it counts for nothing.
- Leaving one out changes the past: a usual month and the finish of this one move with it.
- `--model-sql` gets the right `SUM(spend)` and says nothing of what was left out, as in ADR 0016.
- There is no command for it in the terminal yet.
