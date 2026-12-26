# ADR 0049: Ask what money in is, and count none of it before the answer

Status: proposed (#195)

## Context

A deposit with no category counts as a refund, so it lowers spending. Pay does the same until someone files it. A new person's first Home read "You've spent -$2,552.53". Payments to a card have the same fault when only the card is imported, because there is no other side to pair with (ADR 0013). ADR 0016 gave a way to fix it later. The first total a person sees is still wrong.

The bank's file doesn't say what a deposit is. The person knows.

## Decision

1. **An import marks the deposits to ask about.** On a card: money in from a name that never charged that kind of account, or that says it is a payment. On other accounts: money in whose name says it is pay, or that comes back at least 5 days later at $100 or more, from a name that never charged. Money into savings already counts nowhere. Pairing runs first.
2. **A marked deposit is in no total until it is answered.** The view gives it `spend` 0, so every screen, every answer and the model's own SQL agree. Each answer in Ask says how many it did not count.
3. **Home and the letter ask before they show a total**, one name at a time. There are three answers. Yes files it under `Income` or `Card payments`. "Money back from a store" lets it lower spending. "I'm not sure" shows the total without it, and keeps the question on the page.
4. **`Card payments` is made if it is missing, and left out of totals.** If it exists and counts, a yes leaves it out, and the approval says so.
5. **Pressing an answer is the approval.** The page creates the proposal and approves it in one press, because the buttons and the line under them say all that it does (rule 2). Only an owner can. It is in the write log and the trace like any other. The answer covers exactly the deposits that were shown. If that has changed, it is refused.
6. **An answer holds for the name.** A later deposit from it isn't asked about again. It still gets no category by itself: that waits in Review, and no total counts it meanwhile.
7. **The words and amounts only decide what is asked.** None of them files anything.

## Rejected

- **File pay by itself when the name says PAYROLL.** It would be right most of the time, and a wrong one would drop out of spending with nothing on screen.
- **Count no deposit until it is filed.** Refunds from stores would all have to be settled first.
- **Work it out in the view.** What repeats, and which names are one store, is worked out in Python. A second copy in SQL would drift.

## Consequences

- Refunds from a store that was never charged in the imported files are asked about. That is one more question, with the right answer among the three.
- A one-off deposit into chequing that says nothing about pay still counts as a refund until it is filed.
- A database from before this gets its marks at its next import.
- The letter asks the same question in the same two places: instead of the total, and after it when the answer was "I'm not sure". So it does change something now, where ADR 0048 said that it asks for no change yet.
