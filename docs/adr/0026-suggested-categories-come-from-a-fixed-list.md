# ADR 0026: Suggested categories come from a fixed list, as one proposal

Status: proposed (#135)

## Context

A new household has no categories, and the categorizer can only use categories that exist. The PRD's data model calls for a starter taxonomy of about 20. Something has to get a person from an import to a list that fits their own spending.

The local model is often wrong about a store. On the generated household it placed 15 of 20 stores right.

## Decision

- **The model picks from a fixed list of 21 names, plus the household's own.** It can't add a name. Code drops any other answer, as for the categorizer (ADR 0023).
- **Only categories that some store needs are suggested.**
- **The result is one `add_suggested_categories` proposal.** It holds the names, and which stores the model put in each. The card's counts and amounts come from the database, and every store is named, those it could not place too.
- **Approving adds the categories and nothing else to household data.** Each store's guess goes to the review queue, where it waits like any other. It has no confidence, so no bulk approval takes it.
- **Changing the list makes a new proposal and closes the old one**, because a stored proposal is never edited (ADR 0014). A person can rename, merge and drop. The model is not asked again.
- **A store is asked about once.** All its spellings and its refunds go together, using the grouping that spending answers use.

## Rejected

- **Let the model name the categories.** Two runs would not agree on names, and bank text could put its own words on the card.
- **Set the transactions' categories in the same approval.** One click would apply hundreds of guesses, about one store in four of them wrong.
- **Add the whole starter list at import.** Most households would get categories they never use, with nothing to say why.
- **Edit the waiting proposal.** What was approved could then differ from what was shown.

## Consequences

- Changing the starter list changes what the model sees, so its accuracy must be looked at again.
- Someone who wants other names has to rename. Later runs use their names.
- The page can change and approve a list, but not ask for one, because it runs no model.
- After an approval, each store is one group to go through in the review queue ([ADR 0027](0027-review-by-store.md)).
