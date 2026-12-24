# ADR 0033: Two checks in code flag odd charges, and a flag is a question

Status: proposed

## Context

The PRD asks for flagged charges with a one-line reason, and a way to mark one as expected (user story 4). A flag that is wrong costs more than it looks: after a few, nobody reads them. `flag_dismissal` has been in the schema since the first migration, and nothing used it.

## Decision

- **Two rules, in code** (`unusual.py`). The same amount, at the same store, on the same account, within 3 days. And a store that charged the same amount three months in a row, and then more.
- **Both are written to miss things rather than to be wrong.** A bill that differs each month is never a price rise. A store with other charges in between isn't one either.
- **A habit is not a mistake.** If a store charged one amount twice within 3 days before last month, it is quiet from then on. Twice in both of the months that are looked at is still flagged.
- **A refund of the same amount settles a double charge.**
- **Only this month and last month are looked at.** Older ones are harder to dispute, and would pile up.
- **Marking one as expected is a proposal** (`expect_charge`), like any other write. It covers one store, one amount and one reason. A new price that was accepted can still be charged twice.
- **It can be taken back.** The Agent screen lists what was marked, next to the rules.
- **A check that could not run says so.** It never reads as nothing found.

On 300 made-up households there was one false alarm in two months of charges. 298 of 300 planted double charges were found, and the other two had been refunded. All 300 planted price rises were found ([evals](../evals.md#odd-charges)).

## Rejected

- **A model that decides what is unusual.** It can't say how often it is wrong, and could be steered by a store's name.
- **An amount far above the usual at a store.** Groceries for a party would be flagged, and a person already knows about those.
- **A smallest amount for a double charge.** Two fares or two coffees are the likely false alarms, and marking one as expected settles that store for good.
- **Marking as expected without an approval.** It would be the only write that skips one.
- **Contacting the store.** Redoubt has no way out of the computer, on purpose.

## Consequences

- Real bank lines will give more false alarms than made-up ones, whose amounts rarely repeat. Transit fares and parking are the likely ones.
- A yearly price, two subscriptions at one store, and a price in another currency are all missed.
- The SQL only narrows the rows to the ones that could matter. The rules are in Python, because which spellings are one store is worked out there.
- `Notices` is shared, and knows only labels, a question and a form. The rules stay in the finance pack.
