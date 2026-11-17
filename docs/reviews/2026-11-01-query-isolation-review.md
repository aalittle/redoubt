# Query isolation review, Nov 1, 2026

One independent reviewer read `query_isolation.py` and its tests without the author's reasoning, and attacked them on a throwaway database. The author reproduced findings 1 to 5 before acting on them.

No way was found past the row limit, the value cap or the read-only transaction.

| # | Finding | Severity | Outcome |
|---|---|---|---|
| 1 | A server error can quote a huge value, and libpq buffers it before any cap: `repeat('x', 190000000)::int` grew the harness by 1.5 GB | High | Not fixed: needs an architecture decision. #36; visible as a strict `xfail` test |
| 2 | Functions that ignore cancel (`xpath`) kept the call running: 8.9 s, and 74 s at twice the input | High | Fixed on the client: the timer shuts the socket about 1 s after cancelling. The server's work and its connection slot remain (#36, #37) |
| 3 | `pg_logical_emit_message` writes to the WAL in a rolled-back, read-only transaction | Medium | Fixed in #7 |
| 4 | `setseed`, and the names of custom settings, survive `ROLLBACK` and `DISCARD ALL` | Medium | Not fixed: owner decision. #38. §6.6 no longer claims nothing carries over |
| 5 | Row counts of private tables and other metadata are readable through system views | Medium | Not fixed: belongs to the grants. #37 |
| 6 | The `prepare=True` test passed with `prepare=True` removed: the named cursor gives the same error, after the statements had already run | Medium | Fixed: the test now checks that nothing was committed |
| 7 | The prepared-statement test passed without the cleanup, because psycopg reuses a statement for the same text | Low | Partly fixed: the text varies, but the test shows only that statements do not build up. The pool's own rollback also drops them, so it does not isolate our cleanup |
| 8 | The repeated-cancel loop was untested | Low | Removed: one cancel, then the hard stop |
| 9 | The semicolon scan takes time proportional to the length squared on some input, before the timer starts: 4 s at 133 KB | Low | Fixed: SQL is capped at 20,000 characters |
| 10 | Misleading text: errors called "safe to log", though they can quote data; a false claim about late cancels; `limit 0` hides that planning can run functions | Low | Fixed |
| 11 | An interrupt during cleanup could lose the pool's only connection (reasoned, not run) | Low | Fixed with `try`/`finally`; no test |

Removing each control by hand afterwards found one more: with `DISCARD ALL` removed, no test failed, because generated SQL can no longer make state that only `DISCARD ALL` clears. It is now described as a second line of defence, and tested with planted state.

A second pass on the changes found that the pool rolls back any connection returned mid-transaction, so our `ROLLBACK` has a backstop that tests cannot separate from it: replacing it with `COMMIT` is caught, and removing it is caught only because `DISCARD ALL` then fails and the connection is replaced. That pass also raised the error-memory figure (800 MB against 585 MB, for a 100 MB value) and showed the `xpath` test never checked the server was still busy. Both are fixed.

Not checked: timer races under injected faults, network failures, the cancel path on libpq older than 17, and an exhaustive audit of `pg_catalog` functions.
