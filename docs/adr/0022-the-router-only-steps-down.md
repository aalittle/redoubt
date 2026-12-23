# ADR 0022: The router is asked before every call, and only steps down

Status: proposed

## Context

Design sections 4 and 10 say when a cloud model may be used and what the caps are. They leave open when that is checked, what happens in the middle of a run, and where caps are kept.

## Decision

1. **Checked before every model call, not once for each run.** Today an import refuses to add real rows to a synthetic household, so the answer should not change while a run is going. The check costs one small query and does not depend on the importer staying that way.
2. **A run only moves down:** cloud, local, rules. It never goes back up, so a failure can't cause a loop, and nothing the local model did is later sent to the cloud.
3. **A refused cloud question is answered by the local model, with a notice.** Refusing to answer would teach people to turn the switch on and leave it on.
4. **A budget that can't be read, or a call that can't be counted, ends the run.** Neither is a yes.
5. **Caps belong to a member and a route,** in `budget_cap`. The unused caps on `AgentSpec` are removed: a control that looks real and does nothing is worse than none.

## Alternatives

- **Reserve tokens before a call,** so a cap can never be passed. It needs a count before the call and a refund after it, to save at most one call.
- **Treat a failed cloud request as free.** It may be billed, and it did send data. It is counted as a guess from the size of what was sent.
- **Retry the cloud on "too many requests".** Rule 9 allows no silent retries, and the local model is there.

## Consequences

- A cap can be passed by one call.
- An agent must allow the local route. The registry refuses one that does not.
- A question that ends in rules is two runs: the one that ran out, and the one that answered. The promises strip counts both.
