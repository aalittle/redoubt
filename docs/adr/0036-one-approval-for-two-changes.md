# ADR 0036: Filing a store and adding its rule is one approval

Status: proposed. Amended by [ADR 0047](0047-one-signature-for-what-was-read.md), which replaces "a list of any changes in one proposal" under Rejected.

## Context

Choosing a category by hand set the rows at once and left a rule waiting for a second approval ([ADR 0027](0027-review-by-store.md)). The person had made one decision. The second card came later, on another screen, about something they had already settled. That is managing the harness, not the household's money.

The second approval did one useful thing: it showed the rule. So the rule has to be shown before the first one.

## Decision

- **As soon as a category is chosen, the page shows the rule that would go with it**: its exact text, how many of the ticked rows it matches, and every description it matches today. The rows themselves are listed above it.
- **Saving then applies both in one approval, or neither.** The button says so: "Save 5 rows and the rule".
- **The rule has a tick box, ticked at first.** Unticked, only the rows are set, and no rule is proposed later either.
- **What was shown is what is done.** The page sends the rule back. The server works it out again, and refuses if it is another one by now.
- **A pack can make a kind of proposal that holds one change of each of two or more kinds** (`together` in `approvals.py`). Each part is checked, applied and described by its own kind, in one transaction. So nothing can be done this way that its own kind would refuse. The harness doesn't know what the changes are.
- **If the rule can't be shown, the old way stands**: the rows are set, and the rule waits for its own approval, because nobody has seen it.

This changes one line of ADR 0027: on the page, a correction no longer proposes a rule that waits. The rule is chosen as before.

## Rejected

- **Approving the rule without showing it.** It decides what is suggested from then on.
- **Two proposals approved by one click.** The second can fail after the first is written.
- **A list of any changes in one proposal.** Each combination is named by a pack, so that a new one is a decision and not an accident.
- **Unticked at first.** Most people would never have a rule, and would file the same store again every month.

## Consequences

- Someone who saves without reading adds the rule too. It only suggests, a person approves what it suggests, and the Agent screen can remove it.
- Choosing a category asks the server once, and again when a row is ticked or unticked. The button waits for the answer.
- `redoubt correct` still proposes a rule that waits, because the terminal doesn't show it first.
