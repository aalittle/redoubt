# ADR 0014: A stored proposal can't be edited, and every decision has its own trace

Status: proposed (#75)

## Context

A person approves what they were shown. The design (section 5) says apply runs in one transaction and rechecks the role, but left three gaps:

- The app's database role could change any column of a proposal. Anything that can run SQL as the app, or a bug in it, could swap the payload between showing it and approving it, and the log would show a clean approval.
- The approval trace was named after the proposal alone. The writer never overwrites a trace, so a viewer's refused attempt would have taken the name and blocked the owner's real approval.
- Nothing said what happens when the decision can't be traced. Rule 6 says a decision that is not in the trace did not happen.

## Decision

1. Migration 0002 lets `redoubt_app` change only `proposal.status`, never delete a proposal, and never change or delete an `approval`. A changed mind is a new proposal. `redoubt db migrate` audits this.
2. Each attempt to decide writes its own file, `approval-<proposal_id>-<random>.jsonl`, including refused ones. `redoubt trace <run_id>` shows a run's later decisions, and `redoubt trace <proposal_id>` works too.
3. The `approval` event is written as the last step inside the database transaction. If it can't be written, the transaction rolls back and the proposal stays pending.
4. Only a failed apply step closes a proposal as `failed`. Any other error, such as a lost connection, leaves it pending: it says nothing about the proposal, and may have come before the permission check.
5. An apply function must return every row it changed. One that returns none is undone, because its write would be missing from the log.

## Consequences

- A trace can say `applied=true` for a transaction whose commit then failed. An `error` event and an `applied=false` event follow it in the same file, unless the process died at that moment. The `approval` and `write_log` tables are the record; the trace explains them.
- The harness trusts a pack's apply function to report its changes honestly. It catches an empty list, not a short one. Apply functions are pack code and are reviewed as such.
- Whoever holds the app's database password can still insert a proposal, mark it approved, and write `txn` directly. The proposal rules protect against bugs and against the model, not against someone with a shell on the Mac (ADR 0004).
- The status itself can still be changed by the app role, so "failed is final" is a rule in the code, not in the database.
