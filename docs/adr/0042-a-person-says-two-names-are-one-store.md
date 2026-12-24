# ADR 0042: A person can say that two names are one store

Status: proposed (#178)

## Context

`stores.py` joins the ways a bank writes one store, from the letters alone. It leaves apart what the letters can't show: `AMZN MKTP CA` and `AMAZON.CA`, or a service that bills under another company's name. Then a total by store is too low, a price rise across the two names is missed, and the person files the same store twice.

Joining more by itself is not an option. A wrong join changes totals with nobody looking.

## Decision

- **A match is two of the names the pack already has, and which of them both go by.** It is a `match_stores` proposal. Only an owner's approval makes it count.
- **It is used everywhere a store is.** Answers, Home's checks, the review queue, and suggestions from a store's other purchases all group through `group_stores`, which takes the approved matches.
- **It changes no transaction.** It changes which names are counted together, so the household's total spending is the same before and after.
- **Taking it back restores what was there.** `unmatch_stores` marks the row with `removed_at`. Each match keeps only its own two groups of names, so taking back one of two leaves the other as it was approved. Suggestions waiting at that store are dropped, because they may rest on the match. The next look finds the rest again.
- **A rule for the store reaches the matched name too**, unless it is an `exact` rule. A rule that matches the description's own words goes first.
- **If the matches can't be read, no total is given.** A total without them would be too low and look right.

## Why a rule may reach further here

[ADR 0027](0027-review-by-store.md) refused rules that match a store, because their reach would grow with each import and no approval. Here it grows only to names in a match that a person approved, and to a new spelling that the code joins to one of them. The rule's own card counts what it reaches. A rule still only suggests.

## Rejected

- **Renaming the transactions.** It would lose what the bank wrote, and the undo would have to guess.
- **A match with any number of names.** A yes to five names is a yes to the wrong one among them. One pair is one question.
- **Typing a new name for the store.** The name must be one that is there, so that an approved match never points at nothing. It costs a clearer name, such as `Amazon` for `AMAZON.CA`.
- **Changing the rules that exist.** The match would then have to remember each change to undo it.

## Consequences

- Three spellings that the code leaves apart take two matches.
- If two matches share a name, all the names are one store, and the newest match names it.
- Two names filed under different categories stop suggesting either one, as in [ADR 0029](0029-a-stores-other-purchases-suggest.md). The card says so.
- A charge marked as expected at either name stays expected at the whole store.
