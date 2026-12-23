# ADR 0021: A note is saved only by its member, and a separate agent suggests them

Status: proposed (#112)

## Context

Design section 8 fixed most of memory: typed entries, one copy of the text, row-level security, retention. Building it raised five questions the design left open or got wrong.

## Decision

1. **The text goes into `memory_entry` in the transaction that stores the proposal.** A proposal kind may now have a `prepare` step. It puts what was asked for somewhere private and returns what the proposal stores, here an id. A `rejected` step erases it after a no. Only a member's own data may use either.
2. **Typing a note is approving it.** `redoubt memory add` proposes and approves in one step, as `redoubt correct` does, with the same checks and records.
3. **`note_taker` suggests notes, not `spend_analyst`.** The analyst's published accuracy belongs to one prompt and one tool. A second tool would change both.
4. **The type decides who uses a note, not the model.** A shareable type is for all the member's agents. Any other is for the agent that reads it. The card shows which.
5. **A member sees all their own notes, whichever agent they are for.** Row-level security matched one agent, so a note for an agent that was later removed could never be found or erased. `app.agent = '*'` now stands for the member. No agent can have that name.

## Alternatives

- **Text in the proposal, removed later.** Proposals can't be edited (ADR 0014), and a second copy is what rule 11 forbids.
- **Ask on the card whether to share.** What was shown must be what is applied, so a choice made at approval would need a new proposal. Changing it afterwards is one click.
- **Let the reader use aliases,** so that notes reach the default answer. The reader would then need its own checks against a hostile note. Left for later.

## Consequences

- Notes have no effect on the default answer, which has no model in it. The page says so.
- The row and the log of a deleted note stay, with its type, its dates and a hash. Postgres may keep the old bytes on disk until it cleans up.
- At the limit of 100 notes, a suggestion stays pending until the member deletes one. A note they typed is dropped, and they are told.
- If the machine stops between storing a typed note and approving it, the note waits in Review for up to a day.
- A database error in the middle of saving a note could quote it to the person who typed it. The trace gets only the error's type.
