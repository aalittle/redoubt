# ADR 0047: One signature covers what the person settled, and never an unchecked guess

Status: proposed (#194)

Amends [ADR 0029](0029-a-stores-other-purchases-suggest.md), [ADR 0036](0036-one-approval-for-two-changes.md), [ADR 0039](0039-the-page-asks-the-local-model.md) and [ADR 0044](0044-explaining-a-month-is-subtraction.md).

## Context

The new interface is a letter. Redoubt writes one page about the household's money, and one signature at the bottom settles what the person has read. In the audit, a new person had 21 separate store approvals to press.

Three decisions stand in the way. ADR 0036 says each combination of changes in one approval is named by a pack, and rejects a list of any changes. ADR 0039 says the button that approves many at once never takes a guess by the model. ADR 0029 says a person approves each store that is suggested from its other purchases.

The reason for ADR 0039 still holds. The model filed 344 of 500 made-up purchases correctly ([evals](../evals.md)). The other 156 were wrong or had no answer. A signature that swept up its guesses would write the wrong ones too, and look like a decision.

## Decision

### What a signature holds

One signature is one approval that holds a list of changes. A pack names the kinds of change that its letter may hold. Any other kind is refused. For finance, a change gets into the list in one of three ways:

1. **A store filed before.** The suggestion comes from a rule that a person approved, or from the store's own purchases, which all have one category. The letter names the store and its category. If a way of writing the name was never filed, the letter shows it. Signing accepts these without a press for each. This is what changes in ADR 0029.
2. **An answer the person pressed**, such as "both charges are mine".
3. **A guess the person confirmed or changed.** It takes a press for each store. A rule that goes with a choice is shown first and has a tick box, as in ADR 0036.

**A guess nobody touched is never signed.** It isn't in the list or in the count on the button. It stays open, and is in the next letter again. The server checks this and not only the page: each change says how it got into the list, and the server compares that with who made the suggestion. A guess by the model that is listed as "filed before" is refused, and so is the whole signature.

### How it is applied

- **All of it applies, or none.** Each change is checked, applied and described by its own kind, in one transaction, as in ADR 0036. If one can't be, the letter says which.
- **The number on the button is the number of rows in the write log.** One store with three purchases is three changes, and its rule is a fourth. The words beside the button say it by store. The harness already undoes an approval that changes another number of rows than was shown.
- **What was shown is what is done.** Each change carries what the person saw. If that is different by now, nothing is saved.
- **The proposal is stored when the person signs, and not before.** Proposals expire after 24 hours, and a letter can be read over days. Until then the choices are only on the page.
- **Taking it back is an approval of its own**, for one whole signature. It returns each row to what the write log says it was before. If a row has changed since, nothing is taken back, and the letter says which row it is.
- **Only an owner can sign.** Anyone else reads the same letter with no controls.

### The first letter

No store was filed before, so each one is a guess and takes a press. Saving the list of groups saves their names only. A person can check a few stores, sign, and find the rest in the next letter.

### A month that isn't over

ADR 0044 refuses to explain it. The letter needs to, because it is written during the month. It may be explained **when both sides stop on the same day**: December to the 24th, against the average of each past month to its 24th. Part of a month is still never compared with a whole one. The other rules of ADR 0044 stand: the lines add up to the cent, and no cause is given.

### What stays

- [ADR 0031](0031-a-change-must-beat-chance.md): a trend is named only when it beats chance.
- [ADR 0032](0032-where-a-month-could-finish.md): where a month could finish is a range.
- The letter is written when the page opens. Nothing runs in the background or on a schedule.

## Rejected

- **Signing everything on the page, guesses included.** It is one press for all, and saves the wrong guesses with the right ones.
- **A button that confirms every guess at once.** It is the same thing with one more press.
- **A signature that waits until every guess is checked.** One store that a person can't place would hold up the rest.
- **A press for each store filed before.** The person has already decided those. This is the work the letter takes away.
- **A list of any kind of change.** Then a new kind would be signed in bulk without anyone deciding that it should be. A pack still names each one.
- **One approval for each change, sent together.** The third can fail after the first two are written.
- **Counting stores on the button.** The write log counts rows, and the two would not agree.

## Consequences

- A wrong join of two stores can now be signed without a press. For example, two shops paid through `PAYPAL *` can be taken for one. The letter names the store and shows a new spelling, and that is the only check. Taking the signature back undoes it.
- The first letter still takes one press for each store. What goes away is the separate approval for each.
- The server knows that a guess was sent as checked. It can't know that the person looked.
- An answer that changes nothing, such as "the second charge is a mistake", has nothing to sign until there is a kind of change for it. It must not be in the count.
- Review and its buttons stay as they are until the letter can do everything they do (#204).
