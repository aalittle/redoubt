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
- **The letter opens the page, and the menu is gone.** Review, the import, notes, what the agent may do, and asking the model with its trace are enclosed papers. A question that is running, and its answer, stay while the paper is closed.
- **Old addresses still work.** A bookmark of Review or Trends opens the paper that has it now.
- **A new household starts at the import**, and gets its first letter after the first list is saved.
- **The three promises stand at the foot of the page**, under the papers, and are checked as before.
- **What if and Explain a month stay on Trends**, which the letter encloses.

### Where everything went

| The old screen | What it did | Where it is now |
|---|---|---|
| Home | This month, a usual month, the chart, odd charges | The letter |
| Home | This month by category, and its rows | Press the total in the letter |
| Home | Leave a purchase out, count it again | Its row, and the letter's count of those left out |
| Home | This is expected | A button under the sentence |
| Home | Settle the stores with the most money | Pencil, in the letter |
| Home | Since you last looked, and what is left out | The end of the letter |
| Trends | The year, Explain a month, What if | Enclosed: Trends |
| Regular payments | All of it | Enclosed: Regular payments |
| Ask and trace | A question for the model, corrections, every step | Enclosed: Ask the model, and see every step |
| Import | A bank file, and the first list | Enclosed: Import a bank file |
| Review | Changes that wait, and the whole queue | Enclosed: Review, with how many wait |
| Review | The forms for rules, stores, sections and totals | Enclosed: What you taught me |
| Memory | Notes | Enclosed: Your notes |
| Agent | What it was taught | Enclosed: What you taught me |
| Agent | How it did, what it may do, its tests | Enclosed: What I may do |
| Every screen | The three promises and their proof | The foot of the page |

Home's own code is deleted. What it said about how odd charges are checked, and how the finish of the month is worked out, is now under "What this leaves out" in the letter.

One thing is gone: Home showed a category as a range, up to every purchase that could still join it. The letter shows what is filed, and beside it what is in pencil.

## Rejected

- **Keeping the menu beside the letter.** Then there are two ways to everything, and the first page doesn't say which to use.
- **Fewer papers.** Each of these is something a person can do today.
- **Adding the buttons to the signature.** A signature covers what the letter showed as pencil. Leaving a purchase out from a row three levels down is not in front of the person when they sign.
- **Approving at once, as an answered question does.** An answer to a question says all that it does. One press on a row can be a slip.
- **Listing the section of each category.** Every category has one, mostly from the first list, so the page can't tell which ones a person moved. The form to move one is there.

## Consequences

- Rows in the letter now carry the purchase's id to the browser, as Home's rows do. The page doesn't show it.
- A file layout that a person taught is not listed. The next file at that account shows it, and can change it.
