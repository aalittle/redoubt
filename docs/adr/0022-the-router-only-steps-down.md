# ADR 0022: The router is asked before every call, and only steps down

Status: proposed

## Context

Design sections 4 and 10 say when a cloud model may be used and what the caps are. They leave open when that is checked, what happens in the middle of a run, and where caps are kept.

## Decision

1. **Checked before every model call, not once for each run.** An import can make a household real while a run is going. Rows and the change to `real` are saved together, so a run that has read a real row also sees `real` at its next check, and sends nothing more.
2. **A run only moves down:** cloud, local, rules. It never goes back up, so a failure can't cause a loop, and nothing the local model did is later sent to the cloud.
3. **A refused cloud question is answered by the local model, with a notice.** Refusing to answer would teach people to turn the switch on and leave it on.
4. **A budget that can't be read, or a call that can't be counted, ends the run.** Neither is a yes.
5. **Caps belong to a member and a route,** in `budget_cap`. The unused caps on `AgentSpec` are removed: a control that looks real and does nothing is worse than none.

## Alternatives

- **Reserve tokens before a call,** so a cap can never be passed. It needs a count before the call and a refund after it, to save at most one call.
- **Retry the cloud on "too many requests".** Rule 9 allows no silent retries, and the local model is there.

## Consequences

- A cap can be passed by one call.
- Rows already sent before a household became real have left. Those were synthetic.
