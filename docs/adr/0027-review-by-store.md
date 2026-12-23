# ADR 0027: The review queue goes store by store, and a correction proposes one rule

Status: proposed (#136)

## Context

The review queue made a group of each description. A bank writes one store in many ways, so the generated household's 22 stores were 222 groups. Spending answers and suggested categories already join a store's spellings (`group_stores`).

That grouping is a guess from the names. Before, the group's title was the description itself. Now one title stands for many, so a wrong join could hide.

A correction proposed an `exact` rule from one description. For a store whose description changes each time, that rule never matches again.

## Decision

- **One store is one group**, by the grouping the rest of the pack uses. The pack names each item's group and the page only follows it.
- **Every row shows its own description, and has a tick box.** The group's line says how many ways the store is written. Unticked rows are also left out of the approval by confidence, and stay unticked. A decision sends the ticked rows, by id, and the server changes those or none.
- **A group has a choice filled in only if every row has the same suggestion.** Otherwise each row shows its own, and the person chooses.
- **A choice made by hand is one approval for all its rows**, not one row and then the rest.
- **It proposes at most one rule: the narrowest that matches the most of those rows.** The candidates, narrowest first:
  1. `exact`, with the most frequent description. Priority 50.
  2. `prefix`, then `contains`, with the store's name or the words before its branch or order number (`#12`, `*334`). A bare number stays, as in `PIER 1 IMPORTS`. Priority 75.

  A wider one must match more of the rows. It must also match nothing else today: no other store, no row that was left out, and no row with another category. `contains` needs 8 letters, because a short name turns up inside other words (`ESSO` in `ESPRESSO`). So do words shorter than the store's name, or `THE #9 BAY` would give a rule for `THE`.
- **Rules that exist are counted.** Rows that one gives this category already are left out of the choice. If one gives them another category, only `exact` is proposed, because the older of two wide rules can win. The same rule never waits twice.
- **A row left out on the page is not reached by an `exact` rule either.** If no other description is free, no rule is proposed. `redoubt correct` shows no other rows, so there it still proposes one.
- **The proposal says how many of the rows it matches.** The approval card shows what it matches today, as for any rule.

## Rejected

- **A rule for each spelling.** Many approvals, and none would match the next order number.
- **A new kind of rule that matches a store.** What is one store depends on every name imported so far, so an approved rule's reach could change with no approval.
- **Always `contains` with the store's name.** It would take Costco Gas along with Costco.
- **Groups split by suggestion.** One store would again be several groups.

## Consequences

- A rule often misses some spellings, such as `BRIGHTBASKET*1334`. They come back to the queue, in their store's group.
- A wide rule is checked against today's transactions only. A later store whose name starts the same way would get its suggestion, at confidence 1: a rule for `ESSO` also fits `ESSOTERIC BOOKS`. The person approving the rule is the check.
- Priority 75 puts a store's rule after a correction of one description, and before rules added by hand.
- A group can be approved without opening it. A wrong join, such as two shops paid through `PAYPAL *`, shows only in the count of ways and in the rows.
- `redoubt suggestions` still lists each description, because it approves nothing by group. `redoubt correct` sets one transaction, so its rule is `exact`.
