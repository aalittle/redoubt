# ADR 0052: The letter has charts, and three findings that say what differed

Status: proposed (#197)

## Context

The letter was sentences only. It said that a month was over a usual one, and not how it got there, where it could finish, or how the year went. Home and the Trends screen (until now called Year) already work those out, with rules for what may be said (ADR 0031, ADR 0032).

## Decision

1. **No new statistics.** The day-by-day chart is Home's own block. Its finish is a range, with how often such a range came true, and needs 6 full months. A change over the year is named only when `trend.py` finds one, which needs 10.
2. **Up to three findings**, each with a small line of its months and its rows one press away:
   - which full month came to the most, and how far over the average;
   - whether the category furthest from usual had more purchases, or dearer ones;
   - which categories changed over the year, or that none clearly did.
3. **They say what differed and never why.** The figures don't hold a reason.
4. **More often, or dearer, is the larger of two parts.** The part from the count is the extra purchases at the usual size. The part from the size is the extra on each, times this month's count. Refunds are left out. A category with less than one purchase in a usual month is passed over, because it has no usual size.
5. **The findings are one block at the end**, built by one class, so that they can move to Trends.
6. **A closer look has the months too**, for all categories and for each one. What has no category can't be asked about by month, so it has none.
7. **Every chart has its numbers in a table**, closed until pressed, on every screen that draws these charts.

## Rejected

- **A forecast for a category.** There is too little in one category to say how often it would come true.
- **Naming the largest rise when nothing passes the test.** In made-up households where nothing changes, something always looks like it did.

## Consequences

- The letter asks about as many questions as Home and Trends together. All are read-only and fixed.
- "Came to the most" is a fact about past months and not a trend, so it needs only 3 full months.
- A 12-month chart on the answers in Ask comes with #200, which changes that page.
