# ADR 0032: Where a month could finish is a range from past months

Status: proposed

## Context

Halfway through a month, whole months can't say whether it is a heavy one. Two questions matter then: is this more than usual by now, and where will it end? The second is a forecast, and a forecast of money that looks exact is easy to believe and often wrong.

## Decision

- **This month so far is compared with past months on the same day.** Its line is drawn beside the average month, and a band from the lowest to the highest of up to 12 full months.
- **The finish is a range: so far, plus the least and the most that any past month added after that day.** Nothing is fitted. A person can check it from the rows.
- **It needs 6 full months.** With fewer there is a line and no finish.
- **The page says how often it came true.** Each past month with at least 6 before it is replayed from only those. Replaying each month from all the others says nothing: the lowest and the highest would always miss, and no other ever.
- **The line stops at the last day with a purchase.** The newest file may end before today, and a flat line to today would say that nothing was bought.
- **Amounts at the finish are whole dollars.** The low end is rounded down and the high end up.

On 300 made-up households, the month finished inside the range 82% to 87% of the time with 11 months before it, and 70% to 77% with 6 ([evals](../evals.md#where-a-month-could-finish)).

## Rejected

- **One number.** It would be wrong every month, and look exact.
- **The average plus a margin from the spread, set for 90%.** It came true 89% to 96% of the time. The range was 16% to 19% wider, and a person can't check it by hand.
- **Scaling the month so far, such as "at this rate".** Rent on the 1st would make every month look ruinous on the 2nd.
- **A model's forecast.** It could give a reason for any number.

## Consequences

- About one month in six ends outside the range, and more with less history. The page doesn't call it a promise.
- It knows nothing about plans, seasons or a holiday. The first December may well be over it.
- If one account's newest file ends sooner than another's, this month looks lower than it is, and so does the finish. The page says so. It can't yet tell which account that is.
- It is not budgeting advice: there is no target, and nothing says what to do.
- `Buildup` is shared, and knows only steps and sizes. `pace.py` stays in the finance pack until another pack needs it.
