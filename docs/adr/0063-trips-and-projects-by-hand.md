# ADR 0063: Trips and projects, put together by hand

Status: proposed (#231, part of #172)

## Context

"What did that trip cost?" crosses categories: flights, hotels, meals. A purchase has one category, and that should stay what it was.

## Decision

- **A trip or project is a name with a first and a last day.** They are one thing in the code, `trip`. "Kitchen renovation" works the same as "Lisbon".
- **The purchase points to its trip** (`txn.trip_id`). So it is in one at most, and no sum can count it twice. Categories and every other total stay as they were.
- **A person puts purchases in, through a proposal.** The card lists every purchase. Up to 1,000 fit in one trip.
- **The days only help to look.** Rent and bills fall on them too. The form offers what was bought on those days, one category at a time. A purchase from another day goes in by itself.
- **Only what a total counts can go in**: posted purchases, and refunds that have a category. One left out of totals later drops out of the trip's total too, and the answer says so.
- **All parts of a split purchase are in the trip** that the purchase is in.
- **Ask reads the name.** With "trip", "project", "holiday" or "vacation" beside it, it is always the trip. Alone, it is the trip unless it is also a category, a store's full name, or a common word such as May. If it is only part of a store's name, the question is declined, and says what to type.
- **Leaving a trip out, comparing two, and a share of one are declined.**
- **Removing a trip leaves its purchases.** It needs the list the person saw. If that has changed since, nothing is removed.

## Alternatives considered

- **Tags, any number on a purchase.** Two tags' totals could not be added up, and a page of them would count some purchases twice. If tags are imported from another tool one day, that importer can choose which of them are trips.
- **A trip is its dates.** Rent would be in every trip, and the flight in none.
- **A category for each trip.** The purchase would lose the category it has, and Dining would drop by what was eaten away from home.

## Consequences

- The local model suggests nothing yet. That needs a measurement on a Mac, so #172 stays open.
- A name can't be changed. Remove the trip, and make another.
- SQL written by the model isn't told about trips.
- A trip with the exact name of a store or a category is only found with "trip" or "project" beside it.
