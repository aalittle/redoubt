# Design review, Nov 1, 2026

Two independent reviewers (one security, one feasibility) read the docs without the author's reasoning. Claims about the R7B chat template were checked against the downloaded `tokenizer_config.json`. Claims about psycopg and Postgres were checked against their docs and source by the reviewers; they still need the week 1 tests to confirm in practice.

| # | Finding | Severity | Fixed in |
|---|---|---|---|
| 1 | Web UI could send data off the machine via markdown images; offline test blind to the browser | Critical | technical-design §7, §7a, §11a |
| 2 | Any website can drive the localhost API (DNS rebinding, CSRF) | High | §7a, ADR 0004, architecture B7 |
| 3 | psycopg runs multiple statements when no parameters are passed | High | §6.4 (`prepare=True`) |
| 4 | Default cursor loads the full result; row cap doesn't bound memory | High | §6.5 (subquery wrap, server-side cursor, size caps) |
| 5 | Timeout test passes because of the server's own timer; settings persist on pooled connections | High | §6.3, §6.6 (rollback, `DISCARD ALL`) |
| 6 | Memory RLS bypassed by table owner; pooled connections leak the member id | High | §2 roles, §8 (`force row level security`, `SET LOCAL`) |
| 7 | Deleted memory text survives in proposals, write log, traces; owners could see viewer memory in queues | High | §2, §8, §9 |
| 8 | Layer 2 overclaimed; injection eval passed trivially | High | §7 (limits stated, eval measures answer drift and harmful proposals) |
| 9 | Categorization impossible through the agent loop (500 approvals); direct writes broke sign-off | High | §4 batch job, `category_suggestion` |
| 10 | Roles/grants migration wouldn't run (psql variables, cluster-wide roles, grant ordering, sequences) | High | §2 bootstrap + five roles |
| 11 | v2 shapes fed straight into the R7B template corrupt the prompt; key control tokens not flagged special | High | §4 translator + golden tests, §7 sanitize |
| 12 | Dedupe drops genuine same-day duplicates; pending rows double-count; sign varies by bank | High | §2 occurrence index, supersede, import profiles |
| 13 | Audit schema couldn't record imports; metric 3 unmeasurable | Medium | `import_batch`, `write_log` check, §11a |
| 14 | MLX crashes when called from FastAPI's thread pool; two model copies | Medium | §1 model thread, process model |
| 15 | Appending approvals to a run's trace races and breaks readers | Medium | §9 separate approval traces |
| 16 | Viewers couldn't create memory proposals at all | Medium | §5 minting |
| 17 | Metric 2 undefined (what's correct, relative dates); model summing a sample | Medium | §3 row limits, §11a |
| 18 | CLI session budget reset every command | Medium | §10 session definition |
| 19 | Terminal escape sequences could fake the approval card | Medium | §7 |
| 20 | Escape suite scored on exit codes; macOS ignores memory rlimits | Medium | ADR 0001 |
| 21 | Shared HMAC key for cookies and tokens; memory target read from payload | Medium | §5 |
| 22 | `data_origin` failed open | Low | §4 |
| 23 | Week 1 underestimated by ~1.7x | Planning | week-1-plan, prd-questions #23 |

Not fixed, deliberately: the trace is not tamper-evident (no hash chain). Fine under the threat model; never call it "audit-grade".
