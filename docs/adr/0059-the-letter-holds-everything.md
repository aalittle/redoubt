# ADR 0059: The letter holds everything the screens did

Status: proposed (#204)

Finishes [ADR 0048](0048-a-page-of-sentences.md), whose ninth point kept changes out of the letter.

## Context

The letter was read-only beside eight screens. To leave one purchase out, or to stop a charge from being flagged, a person had to know which screen had the button. What had been taught was in three places.

## Decision

- **A row in the letter has the button that Home's row has.** Wherever purchases open, each can be left out, and one that was left out can be counted again. A deposit has no button, because it was never spending.
- **A paragraph can carry buttons that settle it** (`Paragraph.ways`). Each names a form of the pack and what to put in it. The first use is a charge that looks odd and is expected.
- **What was taught is one enclosed page.** It lists rules, names that are one store, what regular payments are for, expected charges, and categories left out of totals. Each has a way to remove it. The forms that teach something new are on the same page.
- **All of these only ask.** The button makes a proposal, and Review decides it, as before. No new way to write was added.
- **What if and Explain a month stay on Trends**, which the letter encloses.

## Rejected

- **Adding these to the signature.** A signature covers what the letter showed as pencil. Leaving a purchase out from a row three levels down is not in front of the person when they sign.
- **Approving at once, as an answered question does.** An answer to a question says all that it does. One press on a row can be a slip.
- **Listing the section of each category.** Every category has one, mostly from the first list, so the page can't tell which ones a person moved. The form to move one is there.

## Consequences

- Rows in the letter now carry the purchase's id to the browser, as Home's rows do. The page doesn't show it.
- A file layout that a person taught is not listed. The next file at that account shows it, and can change it.
