# ADR 0040: The model is shown how the household files

Status: proposed

## Context

The local model guesses a category from a store's name and a list of categories. It got 69% of 500 made-up purchases right ([evals](../evals.md)). It knows nothing of what this household means by "Shopping", and rejecting a guess told it nothing: the next purchase at the same store got the same one.

## Decision

- **Each batch comes with stores the household has filed**, at most 40. Up to two for each category, those with most purchases first, and up to two for each store in the batch that share a word with it. A word that many stores have, such as a town, counts for little.
- **Each store comes with the categories that were rejected for it.** If the model gives one of them anyway, the answer is dropped.
- **A store with two categories is no example**, and a store is never an example for itself.
- **Nothing is trained.** The examples are read from the database for each batch, so a store filed a minute ago counts, and one filed again is right the next time.
- **A household that has filed nothing gets the same prompt as before**, so what `docs/evals.md` measured still holds for it.
- **`redoubt categorize --compare` measures it on the household's own stores.** It asks about up to 60 stores the household filed, with and without the examples, and prints how often the model agrees. It saves nothing and prints only counts. Stores where a person approved the model's own guess are left out, because it would be marking its own work.

## Rejected

- **Fine-tuning the model.** It needs hundreds of examples and a training run, and a rule already handles a store that was filed once.
- **Showing every filed store.** A long prompt is slow, and hides the stores that matter.
- **Doing it now with the classifier of [ADR 0006](0006-local-classifier-tier.md).** It learns spellings of stores it has seen. Rules and the store's other purchases already cover most of that. The hard part is stores nobody has filed.

## Consequences

- How much it helps isn't known yet. `--compare` says, for each household.
- A store name that tries to instruct the model could now reach more than its own batch, if someone files that store. The names are still only data, checked like any tool result, and the model still has no tools. A person approves each suggestion.
- The prompt is longer, so each round is slower.
- An early mistake is copied until it is filed right.
