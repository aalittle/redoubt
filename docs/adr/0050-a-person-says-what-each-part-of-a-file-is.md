# ADR 0050: A person says what each part of a bank's file is, and sees it read back

Status: proposed (#201)

## Context

Redoubt could read one real bank layout and the generator's own files. Banks order their columns as they like. They also disagree on what a minus means, and on whether 03/04/2026 is in March or April. A wrong reading of either is worse than a refused file, because every total then looks fine and is false.

## Decision

1. **Ask once, on the person's own row.** For an unknown layout the page shows one row and asks which part is the date, the store and the amount.
2. **Read it back in words.** "On December 22, 2026 you spent $145.66 at Warehouse of Wonders." One row each of money out and money in, because one of them alone can hide a wrong sign. The import button works only after that, and the server checks the same thing.
3. **Fill in only what has one candidate.** Two answers are never filled in: which way the money goes, and the order of a date when every date in the file reads more than one way. One date such as 25/04/2026 settles the order for the whole file.
4. **Code does this, not a model.** The same file always gives the same question.
5. **Keep the answer for the account.** It goes in the `import_profile` table, which has waited for this since the first migration, in the same transaction as the rows. A failed import keeps no layout. The change is in the write log.
6. **Ask again when the file changes shape.** Other headings, or another number of columns, mean that the old answer doesn't apply. It is not refused, since a bank may change its export at any time.
7. **Leave nothing out in silence.** Lines above the headings are counted on the page. One that holds an amount but no readable date refuses the file, since it may be a purchase.
8. **The harness knows only that an importer may ask.** `FileQuestion` holds a row, fields and sentences. The page has no words for banks.

## Rejected

- **A list of layouts to choose from.** The person would have to know what their bank's is called, and it could never be complete.
- **Guessing the direction from the most common sign.** It is right for most files. For the rest it turns every purchase into income.
- **A migration with a column for the account.** The layout is named after the account's id, which is enough, and there is nothing to run after an update.

## Consequences

- A bank that swaps its money-out and money-in columns in a file with no headings can't be noticed.
- A wrong answer that a person confirms is imported. There is no way yet to take back an import.
- Semicolon files, amounts such as 1.234,56, PDF and OFX are still refused.
