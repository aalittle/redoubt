# ADR 0012: Packs supply tools and agents through a runtime entry point

Status: accepted, Nov 17, 2026. Amends [ADR 0007](0007-packs-found-through-entry-points.md).

## Context

ADR 0007 gives the harness each pack's `PackDb`: its migrations and read role. `redoubt ask` also needs the pack's tools and agents, and a tool that runs SQL needs a way to reach the database. The design keeps the database handle out of `ToolContext`, so a tool cannot choose which role or connection it uses. The harness may still not import a pack (CLAUDE.md rule 1).

## Decision

A second entry point group, `redoubt.pack_runtimes`, names a function in the pack. Each entry has the same name as the pack's `redoubt.packs` entry, which pairs it with that pack's `PackDb`.

```toml
[project.entry-points."redoubt.pack_runtimes"]
household_finance = "household_finance.pack:runtime_spec"
```

For each run, the harness calls the function with a `PackRuntime` from `src/redoubt/db/packs.py`. That holds `run_query(sql)`, already bound to the pack's read role through `query_isolation.py`, and `today`. The function returns the pack's `PackSpec`, with tools and agents built around that `run_query`.

Because the harness owns `run_query`, it sees every query a tool runs and every result. `redoubt ask` prints the number, SQL and rows from that record, without a new field on the loop's `RunResult` and without trusting what the model says the number was.

## Rejected

- **Change the `redoubt.packs` entry to return a `PackSpec`.** One entry point instead of two, but `db setup` and every database test would have to build tools they never use, for no gain now.
- **A database handle on `ToolContext`.** Any tool could then pick its role or connection, and rule 3 would rest on each pack getting it right.
- **Module-level tools in the pack that import a global pool.** The pack would open its own connections, outside query isolation.

## Cost

Two entry points per pack, which must share a name. `discover_pack_runtimes()` raises if a runtime has no matching `PackDb`, so a mismatch fails at start-up, not halfway through a run. The `PackSpec` is rebuilt per run, which is cheap.
