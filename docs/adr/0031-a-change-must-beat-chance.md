# ADR 0031: A trend is named only when it beats chance

Status: proposed

## Context

Monthly spending jumps about. Compare two halves of any year and most categories look up or down. A screen that puts a sentence on each would be wrong most of the time, and look sure.

The first design compared the last six months with the six before, and called a change real at 3 standard errors, with the spread taken over the whole year. Checked before building, it gave 1 false alarm in 300 made-up households with no change. It also found only 9% of categories whose spending had doubled. A real change widens the whole year's spread, so it hides itself.

## Decision

- **The two halves of the last 12 full months are compared, or of 10.** Fewer say nothing.
- **The spread is taken inside each half, and the bar is 4 standard errors.** On the same 300 households, 7 had a false alarm. It found 47% of doubled categories, 14% of those up by half, and 3% of those up by a quarter ([evals](../evals.md#a-change-in-a-years-spending)).
- **What has no category yet is counted against a change.** Purchases that could belong to the category are added to its lower half. If the change doesn't survive that, the screen says it can't tell.
- **With nothing to report, it says so.** It also says that smaller real changes are missed.
- **It gives no cause and no forecast.**

## Rejected

- **A bar of 3 with the spread inside each half.** It finds 72% of doublings, and gives 38 of 300 households a false alarm. One in eight people would be told something untrue about their year.
- **A percentage, such as "up 20%".** A small category moves that much every month.
- **A model that describes the chart.** It would find a story in noise.

## Consequences

- It is quiet. Most households will read that nothing changed, and some real changes are never named.
- A step in a flat bill is named only if it falls between the halves. Price rises need a check of their own.
- The numbers come from made-up households, whose months are independent. Real spending has seasons, so real false alarms may be more frequent.
- `trend.py` stays in the finance pack until another pack needs it.
