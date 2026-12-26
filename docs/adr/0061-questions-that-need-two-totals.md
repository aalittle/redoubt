# ADR 0061: A difference, a share and what was left over are two readings side by side

Status: proposed

## Context

A reading (ADR 0012) had one set of filters and gave one total. #173 lists what that can't say: differences, percentages, exact dates, and what was left over. Declining them was right. But some were answered as something else, because one word was missed. "How much extra on shopping in Q2 than in Q3" gave Q2 alone.

A better local model could fill in a reading one day. Until then code reads the question, so these are things that code can be sure of.

## Decision

- **Three kinds of answer: `difference`, `share` and `left_over`.** Each is two ordinary readings, and the same code that builds one total builds each side. So a difference can't disagree with the two totals asked for one at a time. The answer is one row: the result, then the two it was worked out from.
- **`against` is the other side of a difference**: other names, other months or other days. The sides may differ in one way only. "Dining in October than gas in September" is declined.
- **`share_of` is the larger total**: all spending, all income, or the names that the question gives after "of". "What share of dining was at Starbucks" is a share of Dining.
- **What was left over is income minus spending**, of everything. Money moved to savings is in neither, so it counts as left over.
- **`days` takes the place of `months`** when a period isn't whole months. Weeks run from Monday to Sunday. "The past 10 days" has today in it. "After October 5" is declined, because it doesn't say where it ends.
- **`max_amount` stands beside `min_amount`.** Money has whole cents, so "at least $50" is shown as "over 49.99".
- **For these kinds every word must be known.** A question about one thing can be checked against its one name. With two sides, a missed name turns the question into another one that looks right. So any word that isn't a name, a period or in a short list declines it, and is named.
- **"Less" swaps the sides**, so that the answer is above zero when the person is right.
- **All spending in a period needs no special word.** "How much did I spend last month?" was declined unless it said "in total". It is answered when it has nothing but plain words of asking.

## Rejected

- **Let the model subtract.** It is arithmetic, and the model got the kind of answer right for 18 of 40 questions.
- **Two questions, and the person subtracts.** It works today, and is what they came to avoid.
- **Guess at the nearest name.** "Wallmart" may be Walmart, and may be a store there is no record of.

## Consequences

- The reading shows four more lines, for every question.
- A difference or share of counts and averages is still declined. So are "than usual", a change as a percentage, three things at once, and a second period in one question.
- A category left out of totals can't be a share of spending. It is declined and says why.
- The letter's sentence (ADR 0055) has no lists for these, and says so.
