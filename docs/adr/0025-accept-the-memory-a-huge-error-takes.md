# ADR 0025: Accept the memory a huge database error can take

Status: proposed, Dec 22, 2026. Owner to confirm.

## Context

`query_isolation.py` caps what a generated query can return. It can't cap an error. Postgres may quote a value in its error message, and the client library holds the whole message before our code sees it. `select repeat('x', 100000000)::int` grew the harness by 585 to 800 MB ([#36](https://github.com/aalittle/redoubt/issues/36)). A value can reach 1 GB, so the worst case is about 8 GB. That figure is worked out from the smaller ones, not measured.

## Decision

Accept it. `test_error_with_a_huge_value_does_not_grow_memory` stays as an expected failure that names this ADR.

## Why

- **It can only slow or crash the harness.** No data is read or changed by it.
- **It needs the model to write a strange query.** By default code builds the SQL from the reading, so this path is open only with `--model-sql` or an agent without a reader. Injected text could ask for it, which is the realistic way it would happen.
- **The person can start the program again.** It is one program, for one household, on their own Mac.
- **The fix costs more than the harm.** A helper process per query would need the read role's password handed to it, its own time and memory limits, and a second path for every result. That is new code at the most important boundary in the project.

## What would change this

- The harness serving more than one household, or running where nobody can restart it.
- Seeing it happen outside a test.

Then the fix is the helper process: the sandbox's launcher (ADR 0024) already watches a child's memory and ends it.

## Rejected

- **Refusing queries that call `repeat` and the like.** Many functions can build a long value, so a list would always be missing one.
