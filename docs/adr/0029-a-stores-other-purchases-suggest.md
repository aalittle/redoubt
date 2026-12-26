# ADR 0029: A store's other purchases suggest its category

Status: proposed (#144). Amended by [ADR 0047](0047-one-signature-for-what-was-read.md): in the letter, a signature accepts these stores without a press for each.

## Context

A bank writes one store in many ways. A rule matches some of them, so a new spelling of a store that is already filed comes back to the review queue with no suggestion (ADR 0027, consequences). The person answers the same question again.

ADR 0027 rejected a rule that matches a store. Its reach depends on every name imported so far, so an approved rule could start to match other rows with no approval.

## Decision

- **When every filed purchase at a store has the same category, the job suggests that category for the store's other rows.** What is one store comes from the grouping that the queue and the answers use.
- **Rules go first.** A person approved each one. A store's suggestion takes the place of a waiting guess from the model, because it rests on what the person decided and the guess doesn't.
- **Two categories mean no suggestion.** There is no vote. The store sells more than one kind of thing, or the grouping joined two stores.
- **It has no score.** The grouping is a guess from names. So "approve everything at or above 0.9" never takes one, and the person approves each store. The queue gives the reason: "suggested by this store's other purchases".
- **It has its own source, `store`**, on the suggestion and on the transaction once approved. It is not a rule and not a model.
- **A category that was rejected for a row is not suggested for it again this way**, whoever suggested it first.
- **It runs in the same job as the rules**, so it is found again each time and never goes stale.

## Rejected

- **Filing the rows without asking.** A wrong join would then change totals with nobody looking.
- **The most common category at the store.** At a store that sells two kinds of thing it would be wrong often, and look sure.
- **Asking for several filed purchases first.** One is what the person decided. More would leave out the stores where one answer saves the most work. The person still approves.

## Consequences

- One wrong filing is suggested for the rest of its store, until a second category there stops it or the person corrects it.
- Two shops paid through one service, such as `PAYPAL *`, can be joined by the grouping. If one is filed, the other gets its category as a suggestion. Its own text is on the row.
- On spellings the grouping doesn't know, it mostly says nothing. The numbers are in [evals.md](../evals.md#a-stores-other-purchases).
- Fewer stores are left for the model, so its published accuracy says nothing about a household that already has categories.
