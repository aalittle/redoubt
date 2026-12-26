# ADR 0044: Explaining a month is subtraction, and says what differed

Status: proposed (#169). Amended by [ADR 0047](0047-one-signature-for-what-was-read.md): a month that isn't over may be explained when both sides stop on the same day.

## Context

"Why was November higher?" is the question the Year screen raises and doesn't answer. ADR 0031 decided that a change is named only when it beats chance, and that no cause is given. Any month differs from the average by something, so an answer here could undo that: it would always find a story.

## Decision

- **It answers only when asked.** The person picks a month. The screen never points at one.
- **It says what differed, and not why.** Each category's month is set against its usual month, and the differences are sorted. The screen says that this is no sign of a trend.
- **It says how ordinary the month was**: higher than how many of the other full months. That is a count, and not a test.
- **A usual month is the one Home shows**: the average of up to 12 full months, with the chosen one among them. A second meaning for the same words would give two numbers for one month.
- **The lines add up to the difference, to the cent.** Averages are rounded so that they add up. If the lines and the total come out different, because an import came between the queries, no figure is shown.
- **`Travel` counts here.** Elsewhere it is left out of the monthly figures, because one trip hides everything else. Here the trip may be the answer. The figure without it stands beside the others, so the screens can be compared.
- **What has no category is a line of its own.**
- **A line names up to three stores that went the same way as its category**, and its largest purchase. Its rows are one press away.
- **It is a closer look, opened from the Year screen** (`Choice`, `?pick=`). Its questions run only when the button is pressed, so Year opens as fast as before.
- **No model.** Code gets this exactly right, and it can be checked by hand.

## Rejected

- **Leaving the chosen month out of its own average.** The differences would be up to a tenth larger, and the usual month would not be Home's.
- **Naming only categories that beat chance.** The lines would no longer add up, and the person asked about this month and not about a trend.
- **Explaining the month that isn't over.** Part of a month is never compared with a whole one.
- **A model that writes the explanation.** It would supply the cause that the figures don't have.

## Consequences

- With few full months, the chosen one pulls the average towards itself, and every difference looks smaller than it felt.
- A yearly bill always shows as a large difference in its month. It is one, and the screen can't say that it was expected.
- Filing purchases changes past explanations, because a line is what is filed today.
- Stores are grouped as everywhere else, so two spellings that were not joined are two stores here too.
