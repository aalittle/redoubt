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
4. Only an apply step that can't work closes a proposal as `failed`. Any other error, such as a deadlock or a lost connection, leaves it pending: it says nothing about the proposal, and may have come before the permission check.
5. An apply function must return every row it changed. One that returns none is undone, because its write would be missing from the log. `affected_rows` is a promise too: an apply that changes a different number of rows than the card showed is undone.
6. The payload must read back exactly as it was stored, both when it is created and when it is applied. A validator that converts a value twice, or a field added to the pack while a proposal waited, is refused rather than applied unseen.
7. The card prints values as JSON and wraps its own lines, marking each continued one. Text padded to the terminal's width could otherwise draw a fake line of the card.
8. For a member's own data, the trace holds hashes of the payload and the reason, never the text.

## Consequences

- A trace can say `applied=true` for a transaction whose commit then failed. An `error` event follows it in the same file, unless the process died at that moment. If the connection was lost during the commit, that event says the outcome is unknown. The `approval` and `write_log` tables are the record; the trace explains them.
- The harness trusts a pack's apply function to report its changes honestly. It catches an empty list, not a short one. Apply functions are pack code and are reviewed as such.
- Whoever holds the app's database password can still insert a proposal, mark it approved, and write `txn` directly. The proposal rules protect against bugs and against the model, not against someone with a shell on the Mac (ADR 0004).
- `redoubt trace <proposal_id>` does not ask who you are. Someone who already has the id of another member's private proposal can see that it was decided, though not what it said. Members of one Mac account can read each other's trace files anyway (ADR 0004). The web inspector must filter by member.
- An owner who is demoted while their approval is being applied still completes it. The two happened at the same moment, and either order is valid.
- A database without migration 0002 still accepts approvals, with an editable payload. Checking the database at startup is #40.
- The status itself can still be changed by the app role, so "failed is final" is a rule in the code, not in the database.
