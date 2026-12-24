# ADR 0043: The model names the company, and code finds the matches

Status: proposed (#179)

## Context

A person can say that two names are one store ([ADR 0042](0042-a-person-says-two-names-are-one-store.md)), but first they have to notice. In a list of a few hundred stores, nobody does. The letters don't help: `AMZN MKTP CA` and `AMAZON.CA` have little in common. A model may have read that both are Amazon.

## Decision

- **The local model gets one name at a time to explain, not two to compare.** For each store name it gives the plain name of the company, ten names to a batch. Code compares the answers.
- **Each pair is its own proposal**, `match_stores`, with the source `store suggest`. The person approves or rejects it on the card that shows what is at each name.
- **The model's words are never shown or stored as part of a match.** Both names in a proposal are names the household already has, so bank text that steers the model can at worst propose a wrong pair of them.
- **The model has no tools**, as in [ADR 0023](0023-the-categorizer-has-no-tools.md), and gets names only: no amounts, dates or accounts.
- **Some answers are dropped**: "none", a kind of store, or a way to pay such as PayPal. Otherwise every shop paid through PayPal would be one store.
- **A pair is suggested once.** One that was rejected, taken back, or is waiting is not suggested again.
- **At most 20 proposals in a run**, those with the most money first. It says how many are left.
- **It is a command, `redoubt store suggest`**, as `category suggest` is.

## Rejected

- **Asking "are these two one store?"** With 300 stores there are 44,850 pairs.
- **Giving the model the whole list to sort into groups.** One wrong line would put many names together, and a long list doesn't fit a small model well.
- **One proposal with every pair.** It is quicker to approve, and one wrong pair would hide among the right ones.
- **Matching without asking.** A wrong match changes totals.

## Consequences

- **How well the local model does this is not known yet.** `redoubt evals --suite stores` measures it on 42 names written for it, with traps such as Uber and Uber Eats.
- It can't know a small local shop, so those pairs still need a person to notice.
- It asks about every store each time, so it takes as long as the first run.
- Two services of one company may be suggested as one store. The person decides if that is what they want.
