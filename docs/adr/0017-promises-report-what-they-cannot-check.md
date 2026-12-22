# ADR 0017: The three promises report what they could not check

Status: proposed (#94)

## Context

The page is getting a strip with three promises: no change without approval, no question answered by a cloud model, and you can see what was blocked. Each shows a number for today. The numbers come from trace files and from the database, and each source can be incomplete: a trace can be damaged, a folder unreadable, a refusal dropped at a limit. A number that silently leaves these out makes a promise look kept when nobody knows.

The numbers also cross members. A refused attempt can concern another member's private proposal, and that the proposal exists is itself private (design section 8).

## Decision

1. One endpoint, `GET /api/promises`, returns all the facts at once, so the strip can't mix an old answer with a new one.
2. Anything that could not be checked is counted in `not_checked`: a damaged, empty or incomplete trace, a folder that can't be opened, files past the limit of 2,000, and a refusal from before this change that names nobody. `blocks.more` is true when refusals happened that were never recorded, so the total means "at least". The page may show a tick only when `not_checked` is 0 and no run's route is `unknown`.
3. A run is counted as a cloud run if any part of it used the cloud.
4. A `blocked` event outside a run carries `by`, the member refused, and `private`, true when it concerns one member's own data or a proposal that can't be found.
5. A member sees: blocks in the runs they may already open; every block that is not private; and private blocks of their own, with one fixed sentence in place of the reason. The recorded reason tells "no such proposal" apart from "someone else's", which the person refused was not told.
6. Runs are counted for the member asking, by the same rule as the run list. The page must say whose they are.

## Alternatives

- **Work it out in the browser from the existing endpoints.** `/api/runs` stops at 50, leaves out routes and refused approvals, and skips damaged files silently.
- **Read who was refused out of the event's text.** It would work until someone rewords a message.
- **Count every member's runs.** The promise is about the household, but the count would show how much the others ask. There is no cloud route today. If one is built, this must be looked at again, along with the promise's wording.

## Consequences

- One damaged trace today, whoever's it is, makes the page unable to confirm until midnight. That is deliberate.
- Someone whose private proposal another member tried to decide is not told by the strip. The proposal's own trace shows it.
- If the server's log reached its limit on an earlier day and the server was then restarted, refusals dropped earlier today are not reported.
- A change made straight in the database, around the harness, is not seen. The write log holds what the harness wrote.
- Network traffic is not recorded, so no page may say that nothing left the machine.
