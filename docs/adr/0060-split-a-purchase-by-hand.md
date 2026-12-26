# ADR 0060: A person takes parts out of a purchase, and the rest is worked out

Status: proposed

## Context

A bank gives one line for one trip to a shop. When the trip was groceries and a present, one category is wrong for part of it. #174 asks for this in two steps: split a purchase by hand, then let a model read a receipt and suggest the parts. This is the first step. No model is involved.

ADR 0034 rejected splitting. Its reason was that two rows for one line of the bank's would break every check against the bank. That holds for `txn`, so `txn` is not changed here.

## Decision

- **A part is an amount taken out of the purchase**, kept in `txn_part` with its category. What is left keeps the purchase's own category and is never stored. So the parts and the rest can't disagree with the bank's amount, and there is no sum to check.
- **`ask.transactions` gives one row for each part**, all with the purchase's `id`. A sum of `spend` counts the parts and never the whole as well, on every screen and in SQL written by a model, with no rule of their own.
- **One purchase is still one purchase.** Counts and averages in Ask count ids, the largest purchase adds its parts up, and "over $100" compares the whole amount.
- **`ask.charges` has one row for each line of the bank's.** Regular payments and the flags read it, so a phone bill split in two is still one payment and never looks like a new price.
- **It changes only through an approved proposal**, and so does taking it back. The card shows each amount, what is left and where, and how much the month's spending changes. It changes only if a part goes to or from a category that is left out of totals.
- **The way back takes all of it back.** To change a split, take it back and make another.
- **Rows that a person reads say so**, such as "GENERAL STORE (part of 180.00)".

## What is refused

Money in, and so refunds. Income as a category. A purchase that is pending, because its posted version is another row and the split would be lost. One that moves money between the household's own accounts, or is left out of totals. Parts that leave nothing where the purchase was filed. In turn, a split purchase can't be left out of totals until the split is taken back.

## Rejected

- **Store every part, and check that they add up.** The check would have to hold through every later change of category or amount. Working out the rest can't fail.
- **Replace the purchase with several rows in `txn`.** The next import would bring the bank's line back, and transfers, duplicates and the write log all go by that line.
- **Percentages.** A receipt has amounts, and percentages leave a cent to give to somebody.

## Consequences

- Correcting the category of a split purchase moves only what is left. The parts stay where they were put.
- A rule never sees a part. It files the purchase by its store, as before.
- A refund isn't split. One for a present bought in a split purchase goes under whatever category it is given.
- SQL written by the model isn't told about parts, so that the prompt that was measured doesn't change. Its totals are right. Its `COUNT(*)` counts a split purchase once for each part.
- Reading all of `ask.transactions` takes longer: 40 ms rather than 25 ms for 20,000 rows.
- The page's list offers the newest 100 purchases. An older one is split in the terminal.
- When a model can read a receipt, it can suggest the same proposal.
