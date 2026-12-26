# ADR 0056: A guess is in pencil until a person confirms it

Status: proposed (#198). [ADR 0057](0057-one-signature.md) replaces its save button for each store.

## Context

On Home, one unfiled amount turns every category into a range. Each range is right alone, and together they hide the answer. In Review, a guess by the model and a store that was filed before look alike but for a line of small text. The signature ([ADR 0047](0047-one-signature-for-what-was-read.md)) needs the two apart, because it never takes a guess that nobody touched.

## Decision

1. **The letter's total is one number.** Beside it stands what has no category, and how much of that is in pencil.
2. **Dashes mean "not confirmed", in every bar, and words say it too.** In the letter, a category's own figure is what was filed. What is in pencil follows it, dashed and written out. It is counted once, under what has no category, so the lines still add up.
3. **Stores stand in three groups**: seen before, guessed by the model, and those that nobody has an idea about. The queue says which suggestions are guesses (`QueueItem.guess`). One guess among a store's rows makes the whole store a guess.
4. **One press confirms a guess as it is, and the same button puts it back.** So the keyboard stays where it was. Choosing from the list confirms too.
5. **A choice made by hand shows its rule with a tick box** before anything is saved, as in [ADR 0036](0036-one-approval-for-two-changes.md).
6. **What was settled is kept only in the page.** If the store's rows or suggestion change, it is forgotten, because it was about something else.

Until there is a signature (#199), each settled store has its own Save button. It is the same approval as in Review. The signature takes its place.

## Rejected

- **Ranges in the letter.** They are true and can't be read.
- **Adding pencil to a category's figure.** Then a wrong guess is a wrong number.
- **Color alone for a guess.** It can't be heard, and some people can't see it.
- **A button that confirms every guess.** ADR 0047 says why.

## Consequences

- A reload forgets what was settled and not saved.
- A store whose rows have different suggestions counts as one nobody knows. Review can settle it row by row.
- Home keeps its ranges until the letter takes its place (#204). Its bars are now dashed too.
