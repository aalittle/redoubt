# ADR 0051: The first list of categories is made on the page

Status: proposed (#202)

## Context

A new household has no categories. `redoubt category suggest` makes a list, in a terminal (ADR 0026). A new person had to leave the page in the middle of their first visit, and most would stop there.

## Decision

1. **The page starts the job after the first import.** It does so once. Someone who stops it, or comes back later, gets a button.
2. **The job runs in the background, and the page asks how it is going.** A browser may give up on a reply that takes a minute, and the model has to load first. Closing the page doesn't stop it, and its list waits.
3. **It is the same job as the command's.** The same fixed names, the same proposal and the same trace. Stopping keeps what it has.
4. **Pressing Save on the list is the approval.** The page sends every group it showed, as the person left it. The server refuses if the list is not the one that waits, or if a group is missing. It then makes a proposal and approves it, as the answers about pay do (ADR 0049).
5. **Saving adds names only.** Each store's guess waits in Review.
6. **One name twice is refused.** To put two groups together, a person joins them. The same name typed twice is more likely a slip. In the terminal and in Review, giving two the same name still merges them, as their help says.
7. **With no model there is a plain list.** It is the 21 names that the model picks from. The page says that nothing in it was read from the person's data. It is also what is offered when the model fails or finds nothing.
8. **Income and Card payments don't count as having a list**, since an answer about pay adds them by itself.

## Rejected

- **Add the plain list at import.** Nobody would have seen it before it was saved.
- **Ask in rounds from the page**, as Review does. Each round's answers would pass through the page, and closing it would lose them.
- **Hold the request open until the job ends.** Safari may drop a request that is silent for a minute.

## Consequences

- The progress is kept in the server's memory. After a restart in the middle, the page offers the button again.
- One job at a time for the whole server, which has one model.
