# ADR 0037: What if is arithmetic on past months, and not advice

Status: proposed

## Context

"What would that save me?" is a natural question once the year is on the screen. It is also one step from budgeting advice, which the PRD rules out. A tool that knows what someone spends, and then suggests what they should, needs to be right about their life and not only about their purchases.

## Decision

- **The Year screen has a slider for each category**, starting at its average over up to 12 full months.
- **It answers two things**: what the difference comes to over a year, and in how many of those months it was really that low or that high.
- **It says nothing about whether a change is good.** No target, no nudge, no "you could". "Less" and "more" are said the same way.
- **Nothing is sent or saved.** The page does the sums (`web/src/sliders.ts`), and leaving the screen forgets them.
- **The PRD now says so**: arithmetic on past months is allowed, and advice still isn't.
- **A category needs a usual month.** One with nothing in most months has no slider, and neither has `Travel`.
- **`Sliders` is shared, and the words are the pack's.** The page knows an amount, how many times it counts, and what it was before.

## Rejected

- **Saving a target and warning when it is passed.** That is a budget. It would also need something running in the background.
- **Suggesting where to spend less.** See the context above.
- **Working it out on the server.** Each move would be a request, and there is nothing to look up.
- **Including what has no category.** It isn't known which slider it belongs to. The note says the sums are on what was filed.

## Consequences

- A year is twelve average months. It knows nothing of seasons, prices or plans.
- With much unfiled, every average is too low. The figures above the sliders show it.
- Rent and other fixed bills get a slider too, because the page can't know what is fixed.
