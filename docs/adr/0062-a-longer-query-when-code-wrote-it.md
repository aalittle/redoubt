# ADR 0062: A query that code wrote may be longer

Status: proposed (#215)

## Context

Which of a bank's names are one store is worked out from all of them, in code. So a query that adds up by store carries the list of names. A query may have 20,000 characters, and about 280 joined names fit. Past that, there was an error in Ask's lists of stores, in the letter's stores with no category, and in both queries of the letter's question about money in.

The limit has two reasons ([review of 2026-11-01](../reviews/2026-11-01-query-isolation-review.md), finding 9). No model should write more. And the scan for a final `;` runs before the timer starts, and takes time proportional to the length squared on text such as `$a1$ $a2$ $a3$`, which opens strings that never close.

## Decision

- **SQL that a pack's code built from a reading may have 2,000,000 characters.** That is about 26,000 joined names of the length measured, and the pack reads at most 20,000 names. A query that carries the list twice, for the longest list there can be, is still refused.
- **SQL from a model keeps the limit of 20,000.** That is what `run_generated_sql` uses unless told otherwise, and only the readers' runner tells it otherwise. The model's tool has its own runner.
- **Nothing else differs.** The same read role, wrap, timer, and limits on the result.
- The slow scan is not reached. Code closes every string it opens, and a name can only be inside one. 5,000 names, 380,000 characters, are scanned in 0.02 seconds.

## Alternatives considered

- **Bring back a sum for each name and add up the stores in code**, as Explain a month does (#189). It has no limit on names, but each ranking, list and count needs its own sum in code, and Ask would no longer show the query that gave its answer.
- **A table of names and stores in the database.** Joined names change with each import and each match. A copy could be out of date, and totals by store would be wrong without a sign.
- **Send only the names in the period asked about.** It needs a query before each query, and still has a limit.

## Consequences

- All four queries work for a household with 600 joined names, tested.
- A new runner has the short limit unless it asks for the long one. A test checks that the model's is still 20,000.
- A long query is shown and traced as before: the trace keeps the first 20,000 characters.
- Home's checks and Regular payments still leave the names out when there are too many. Regular payments says so. Home's checks don't, and can miss a price rise then. Both could now carry the names. Explain a month keeps its own way.
