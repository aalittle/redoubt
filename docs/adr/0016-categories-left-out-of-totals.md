# ADR 0016: A category can be left out of totals, and every answer says so

Status: proposed (#89)

## Context

`ask.transactions.spend` is 0 for a paired transfer and for the category named `Income`. Everything else counts. That is wrong for a payment to a card when only the card is imported: the payment comes in with no other side, so it counts as a refund and makes spending too low. A move to savings or an investment has the same problem the other way. The only way around it was to file these under `Income`, which makes income wrong instead.

## Decision

1. `category` has a column `in_totals`, true unless the person changes it. `spend` is 0 where it is false, so every total, count, average and refund follows, including model-written SQL.
2. It changes only through an approved proposal (`set_category_totals`), because one click changes every past total. The approval card shows how many transactions are in the category and how much the spending total changes.
3. The reading names the left-out categories in its `measure` line on every answer they could affect. A silent rule would be a wrong total that looks right (ADR 0012).
4. Asking for a left-out category by name counts it, and the `measure` line says so. An answer of 0 would be false.
5. `Income` can't be set. It is out of spending by its name, and is what the income measure reads.

## Alternatives

- **A list of names in code** (`Card payment`, `Transfer`). People name these differently, and a name that silently changes totals is the problem `Income` already has.
- **Leave the rows out of `ask.transactions`.** Then no question could reach them, and the count of rows would not match the bank's.
- **Pair more transfers at import.** ADR 0013 refuses to pair on amount and date alone. With only one side imported there is nothing to pair.

## Consequences

- Past answers change when the setting does. The trace of an old answer keeps its own `measure` line and SQL.
- `category = 'Income'` stays a special name.
- `--model-sql` gets the right totals, but its prompt does not mention left-out categories. Asked for one by name it may answer 0.
