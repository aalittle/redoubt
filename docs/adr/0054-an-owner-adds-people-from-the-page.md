# ADR 0054: An owner adds people from the page

Status: proposed (#203)

## Context

The first import makes one owner. Nothing in Redoubt could add a second person: it took SQL. So the viewer role, which many rules are about, could not be used by a real household.

## Decision

1. **Adding a person is a proposal of the harness**, `add_member`, and not of a pack. The tables are the harness's. `Registry` has it before any pack is added, so no pack can redefine it.
2. **No agent can ask for it.** A run gets only its pack's kinds.
3. **Only an owner can ask, and an owner approves.** The button asks and approves in one press, as the questions in ADR 0049 do, because it says all that it does. If the second half fails, the card waits in Review.
4. **The household comes from whoever approves**, and never from the payload.
5. **Names differ by more than case**, and hold no hidden characters. People tell each other apart by name in the list.
6. **It is still not a login** (ADR 0004), and the form says so.

## Rejected

- **A terminal command.** The page should be enough to set up a household.
- **An invitation by mail.** Redoubt runs on one computer and sends nothing.

## Consequences

- An owner can add another owner.
- Nobody can be removed or renamed yet. Their notes, decisions and traces point to them, so that needs its own decision.
