# ADR 0030: An agent has a screen of its own, and a rule can be taken back

Status: proposed

## Context

Nothing in the page says whether the agent is any good. The facts exist, in four places: decided suggestions in the pack's tables, rules, each member's notes, and the results `redoubt evals` saves. A rule, once approved, could not be removed at all.

Any agent has a record, things it was taught, limits and tests. What a suggestion is about differs by pack.

## Decision

- **The page is shared and the counts are the pack's.** A pack may offer a `TrackRecord`. It returns counts by month for each way it makes suggestions, what it was taught, and any limits of its own. The harness adds its own limits and the saved tests.
- **Each way of suggesting is counted apart.** A rule a person approved, a store's other purchases and a model's guess are never one score.
- **Right means approved and never changed since.** If another category was chosen, then or later, it counts as changed. A rejected one is counted too, and is not right. One that was approved and given another category later counts in the month it was approved.
- **The page says what that misses.** A suggestion approved without a close look counts as right.
- **Taking back a rule is a proposal** (`remove_rule`), like any other write. It carries the rule's own text, and is refused if the rule is not that one any more. On approval the rule stops suggesting and its waiting suggestions go. What it already filed stays, because a person approved that.
- **A removed rule is marked, not deleted.** Decided suggestions still name it, and they are its record.
- **The tests shown are the newest saved on this computer, with their date.** A file that can't be read is mentioned, because it could be a newer one.

## Rejected

- **One score for the agent.** Rules are nearly always right, so they would hide a model that isn't.
- **Scoring answers to questions.** Nobody records whether an answer was right. Counting corrections would call every unnoticed mistake right.
- **Undoing what a removed rule filed.** It would change totals for many rows in one step that looks small.
- **The published result in `docs/evals/`, when there is none here.** It is from another machine and maybe another version.

## Consequences

- The score is a best case. The evals are the stricter measure, and are beside it.
- A new way of suggesting needs a line in the pack's `SOURCES`, or it is not shown.
- There is no command to remove a rule in the terminal yet.
