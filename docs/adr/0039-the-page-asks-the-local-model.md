# ADR 0039: The page asks the local model, a few stores at a time

Status: proposed. [ADR 0047](0047-one-signature-for-what-was-read.md) keeps the rule that no bulk approval takes a guess, and lets one signature hold guesses that a person checked.

## Context

**Look for suggestions** ran the rules and stopped. The local model was only asked by `redoubt categorize --model`, because it takes minutes and not a moment. Someone who presses that button with 100 stores open expects the model to be asked, and nothing said that it wasn't.

## Decision

- **The button runs the rules, then asks the local model** about each store that is still open.
- **One round is 10 stores**, and the page asks for the next one (`POST /api/queue/guess`). Each round is saved and shown as it comes, with how many stores have been read. **Stop** ends it after the round that is running, and keeps what there is.
- **The page sends back the stores it has asked about**, so that one with no usable answer isn't asked about again. The server keeps no state between rounds.
- **It asks about stores as Review groups them**, with every spelling and the refunds together. The command still asks about each spelling, as when its accuracy was measured.
- **A guess is still a guess.** It has no score ([ADR 0023](0023-the-categorizer-has-no-tools.md)), so the button that approves many at once never takes it, and a person approves each store.
- **After two rounds with no answer it stops**, and says why, such as a missing model or a used-up budget.
- **The model is loaded and asked on one thread of its own** (`OneThread`). The server runs requests on any thread, and MLX ties a model to the thread that loaded it.

## Rejected

- **One long request.** Nothing to see for minutes, and no way to stop.
- **A background job on the server.** It needs a place to keep its state and a way to ask about it. The page can drive the rounds with neither.
- **Asking when the page opens, or after an import.** The model takes about 4.5 GB of memory. A person should start it.
- **A second button for the model.** The person wants suggestions, and shouldn't have to know which part makes them.

## Consequences

- The first press loads the model, and it stays in memory until `redoubt web` is stopped.
- Closing the page ends it after the round that is running.
- Ctrl-C waits for the answer the model is writing.
- The model gets about two thirds of made-up purchases right ([evals](../evals.md)), so many guesses will need another choice.
