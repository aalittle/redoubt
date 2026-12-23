# ADR 0019: A token is for one run, and storing a proposal checks it again

Status: proposed (#76)

## Context

Design section 5 says what a capability token holds and when it is checked. Building it left five gaps:

- Tokens last 15 minutes and a run lasts at most one. Nothing said what happens to them in between.
- The check before a tool runs says nothing about the moment its proposal is stored. The tool can take seconds. In that time the session can end or the member's role can change.
- "The role" could mean the one the run started with or the one in the database now.
- Nothing said what a run does when the check itself fails, because the database is gone.
- Section 10 says a session ends after 30 minutes idle, but no column said when one was last used.

## Decision

1. **A token is for one run, and is revoked when the run ends**, however it ends. The run is in the token's row. The 15 minutes only matter if the process is killed.
2. **`create_proposal` checks the token itself**, in the transaction that stores the proposal, with the token's row locked. It does not trust an earlier check. A proposal from a run can't be stored any other way.
3. **The role comes from the database** when a token is minted and at every check. What the caller says the role is goes in the trace and decides nothing.
4. **A check that can't be done ends the run** with an error. It is not a "no", which would tell the model it lacks permission. It is not a "yes".
5. **Only a token that has just expired is renewed.** One that is also revoked, or whose session ended, is not.
6. **Migration 0003** adds `session.last_used_at` and `capability_token.run_id`, and lets `redoubt_app` change only `revoked_at` on a token. `redoubt db migrate` audits this.
7. **A reading holds no token.** Its SQL is built by code from fields the person can see, and no model chooses a tool. It still has a real member and session.
8. **A tool that proposes must be declared safely.** For household data, only owners may use it. For a member's own data, it must be `sensitive`, or their words would be in the trace before any check runs. A tool may only propose a kind with its own scope.
9. **`redoubt ask` needs a member**, like every other command: the only one, or `--as`.

## Alternatives

- **Bind a token to the session only**, as the design first said. Two runs at once could then use each other's tokens. No one gains a permission by it, but the audit would point at the wrong run.
- **Store proposals after the run ends.** The trace would then need a second file, or an event after `run_end`. Storing during the run puts the check, the proposal and the run in one file, in order.
- **Derive the last use from the `run` table.** A reading has no row there, so a session in steady use would end.

## Consequences

- A database without migration 0003 can't answer questions. The message says to run `redoubt db setup`.
- `redoubt ask` in a household with several members now needs `--as`.
- If the trace fails after a proposal was stored, the run ends in error and the proposal is still waiting. The error names it.
- If the connection is lost while a proposal is saved, nobody knows if it was. The message says so.
- Tokens are bookkeeping inside one process, as `docs/prd-questions.md` (13) says. They stop a mistake in the harness or an agent reaching too far. They do not stop someone who can read the signing key or holds the app's database password.
- The app role can still clear `revoked_at`. "Revoked is final" is a rule in the code, not in the database.
- Imports and category jobs still record a placeholder session. They use no agent and hold no token.
- Ending a session from the web page is not built. `redoubt session end` ends a member's sessions on both surfaces.
