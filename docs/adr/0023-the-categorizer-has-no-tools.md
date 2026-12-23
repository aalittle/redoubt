# ADR 0023: The categorizer has no tools, and its guesses have no score

Status: proposed (#116)

## Context

Design section 4 gives the local model what rules can't place. The model then reads store names, which anyone who can name a store can write. The design asked for a category and a confidence for each.

## Decision

1. **No tools.** The harness puts the batch into the run as a document, checked like any tool result, and reads the reply as plain lines. The most an instruction hidden in a store name can do is spoil the suggestions of its batch.
2. **No confidence.** A model's own number is a guess (ADR 0006 says so). Stored as one, it would let `--approve-above 0.9` approve guesses in bulk. A model's suggestion has none, and the review shows "no score".
3. **Rules and model first, classifier later.** The classifier needs approved categories to learn from, and scikit-learn is a large dependency. The eval suite measures what is missing before it is added.

## Alternatives

- **A `suggest_categories` tool.** A second model call for each batch to end the run, and a tool for an injected name to aim at. It gains checked arguments, which the line parser gives too.
- **Agreement between two readings as a score.** Twice the time. Worth trying if the review queue is a burden.

## Measured

On 2026-12-22, one run on the made-up household: 13 of 21 held-out stores right, 3 with no answer. Of the 192 descriptions in the household itself, 120 right and 18 with no answer. The goal is 90%. On the household's own stores, asking for one, three, five or ten at a time gave between 43 and 46 of 74, so the prompt is not what holds it back.

## Consequences

- Every model suggestion is looked at by a person.
- The design's 0.85 threshold belongs to the classifier alone.
