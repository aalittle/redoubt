# ADR 0046: The model says what a payment is for, and code finds the overlap

Status: proposed (#181)

## Context

The Regular payments screen ([ADR 0045](0045-regular-payments-by-rules.md)) shows what comes back, but not that three of them are for video. Categories don't show it either: they would all be under Subscriptions. The code can't tell from a name such as `CINEVAULT`. A model may know.

## Decision

- **The local model picks a kind for each payment from a fixed list** of 21, such as Video, Mobile phone and Car insurance. It gets the names and how often each is paid, and no amounts. It has no tools ([ADR 0023](0023-the-categorizer-has-no-tools.md)).
- **Each pick is a proposal.** Only what a person approved is on the screen.
- **Code finds the overlap.** Where two stores or more have the same kind and are both still paid, the screen names them and what they cost over a year.
- **It is a fact and not advice.** It doesn't say that one is too many. Two phone plans can be two people.
- **A kind belongs to the store.** It follows the store when two names are matched ([ADR 0042](0042-a-person-says-two-names-are-one-store.md)).
- **It changes no category and no total.**
- **It can be set and taken back by hand**, on Review or with `redoubt payments set` and `clear`. A kind that was rejected isn't suggested again for that payment.
- **It is a command, `redoubt payments suggest`**, as `store suggest` is.

## Rejected

- **Letting the model say which payments overlap.** Nobody could check why, and it would change from run to run.
- **New categories for this.** They would split what a person files as one thing, such as Subscriptions.
- **Letting the model name the kind.** Two runs would not use the same words, and bank text could put words on a card.
- **Guessing from words in the name.** `INSURANCE` is easy, and the ones worth finding are not.

## Consequences

- **How often the local model is right is not known yet.** `redoubt evals --suite payments` measures it on 30 names written for it.
- One approval for each payment. New ones come one at a time after the first run.
- A store with two payments of different kinds, such as an app store, can have only one kind.
- A payment that fits no kind stays without one, and the screen counts how many there are.
