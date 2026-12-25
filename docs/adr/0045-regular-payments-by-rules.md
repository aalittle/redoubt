# ADR 0045: Regular payments are found by rules on dates and amounts

Status: proposed (#180)

## Context

A person wants to know what they pay every month and every year, what is new, and what it comes to. Banks don't mark such payments. The local model could guess from a store's name, but a name doesn't say whether it is paid once or every month. The dates and amounts do.

## Decision

- **Rules in code decide, and no model.** `regular.py` has all of them.
- **A month apart** is 25 to 36 days, so that a weekend doesn't break it. Three payments at one price are regular. So are four that differ, such as a power bill, at a store with nothing else.
- **A new price is the same payment** if it follows a month later and at most doubles or halves. One missing month doesn't end it.
- **A year apart** is 358 to 373 days, at a store with nothing else and at nearly the same price. Seen only twice, it says that it may be chance.
- **The cost of a year is arithmetic**: the latest price for 12 months, or for a bill that differs, the average of the last 12.
- **Stopped means that newer payments from that account were imported and this one isn't there.** An old bank file must not look like a payment that ended. If the account has nothing newer, it is listed as "May have stopped" and left out of the totals.
- **Two names that a person matched are one payment** ([ADR 0042](0042-a-person-says-two-names-are-one-store.md)).
- **Each one opens the payments it was made from.**
- **It gives no advice.** It doesn't say what to cancel.

## Rejected

- **Asking the model what is regular.** It would be slower, and wrong in ways that nobody can check.
- **Weekly and quarterly payments.** They need more rules, each with false alarms of its own. The page says they are missed.
- **Marking a payment as regular by hand.** It can come later. A person would then have to keep the list up to date.

## Consequences

- A new subscription shows after its third payment.
- A subscription at a store with other purchases is found only if its price comes back exactly. One that is paid yearly there is missed until its third payment.
- A habit can look regular, such as a haircut every month at one price. It is on the list, and it is a cost that comes back.
- A list with more than 500 stores can't be read in one answer. The page then says that it can't tell.
