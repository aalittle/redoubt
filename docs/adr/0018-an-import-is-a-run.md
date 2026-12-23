# ADR 0018: An import is a run, and a change shows the step that proposed it

Status: proposed (#98)

## Context

The page shows the trace of a question from start to finish. Three other things could not be followed. An import's trace held one notice and no `run_start`, so nothing listed it and nobody could open it. A change made with a form showed its decisions but not the step that proposed it. Asking again with a corrected field made a second run with no link to the first.

## Decision

1. `run_start` has a `kind`: `question` or `job`. Imports and category suggestions are jobs. Both write a `run_start` and a `run_end`, so every rule about runs covers them.
2. A run belongs to the member who started it. An import from the terminal, or the first one, made before any member exists, uses the same stand-in member as other terminal runs, so only an owner can open it.
3. `run_start` has `corrects`, the id of the run a correction corrects. The server accepts only the id of a question that the member may open. Any other id gets the same 404, whether or not it exists.
4. `GET /api/runs/{proposal id}` starts with a "Change proposed" section. The section is there, and empty, when the step can't be found, so that a missing step does not look like none.
5. That section never shows a run. If a proposal was made inside someone's question, the question stays its member's.
6. A job counts for the cloud promise only if it used a model, or if its route is unknown. The promise is about questions, and "3 runs" after one question and two imports would mislead.

## Alternatives

- **Name an import's trace after the import batch.** A refused import has no batch.
- **Store the trace's id on the proposal.** It would save a search, but needs a migration and a column that only the page uses. The search is limited to the day the proposal was made and the day before.
- **Let every member open an import.** The file's hash and row counts are not private to one owner. But then runs would have two rules for who may open them.

## Consequences

- This changes one consequence of ADR 0017. A refused import used to be shown to every member. It is now inside a run, so it is shown only to whoever may open that run. In the same way, an import that never ended makes the page unable to confirm only for those who may open it. The page's list of limits says that imports of others are left out.
- Files written before this change have no `kind` and are read as questions, which they were, except for old suggestion jobs. Old imports still can't be opened.
- The run list holds the newest 50 questions and the newest 50 jobs, so that jobs don't push questions out.
- "Ask again" on a corrected question repeats it with the correction but without the link. The first trace may be gone, and a repeat corrects nothing new.
- A refused `corrects` leaves no trace event, like opening a run that is not yours.
- An import the page starts still can't be followed live.
- Finding the proposing step reads each trace of up to two days. With thousands of traces a day it would be slow.
