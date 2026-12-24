# ADR 0028: A pack describes a screen, and owns the words for its data

Status: proposed (#139)

## Context

Reading a typed question is the weakest step: 16 of 40 were right the first time ([evals](../evals.md)). A person also has to know what to ask. A screen that always shows the same figures avoids both.

The harness can draw a pack's queue, forms and importer (ADR 0015), and has no shape for a figure. It may not learn what a category or a purchase is (rule 1), and more packs will follow this one. The import rules are tested, but they see Python only. Three files of the page had finance words written into them.

## Decision

1. **A screen is data.** A pack offers a `Screen`: a name, a list of fixed questions, and a function that turns their answers into a `ScreenView`. A view has a headline, a summary, blocks, and what the figures leave out. The harness draws every pack's screen the same way.
2. **Five blocks:** one figure, one series over time, one list of parts, several small lines, and a link to the review queue. A new one is added when a pack needs it.
3. **A question is a whole reading.** The pack states each field, as a person's correction would, so there is no text to misread. It is the same `Reading` that Ask shows (ADR 0012).
4. **Every number names its question.** `screen_json` refuses a figure whose question was not asked, because nobody could check it.
5. **No answer is not a zero.** A question that failed reaches the pack as `None`. The pack says it can't tell.
6. **The rows behind a number are one press away.** A question can carry a second query that finds them. It is built from the same conditions as the answer.
7. **A pack's first screen opens the page.** Ask is one press away. Someone who has just arrived has no question yet.
8. **A screen can settle the few groups that matter most.** The pack says which come first and what each is worth. The page keeps that order, and uses Review's own code for the decision.
9. **The pack owns the wording** for the few places where the page must name the data (`Wording`). A test fails if a finance word appears in `web/src/`.

## Rejected

- **The pack sends HTML.** Data from a bank would reach the page as markup (rule 10).
- **A layout language: columns, sizes, conditions.** One pack can't show which of it is needed.
- **The harness works out figures from a pack's tables.** It would have to know what they mean.

## Consequences

- A pack that wants another shape must change the harness. That is on purpose while there is one pack.
- The word test holds a list of finance words. A second pack adds its own.
- Two packs with screens still can't run together. `redoubt web` refuses to start, as before.
