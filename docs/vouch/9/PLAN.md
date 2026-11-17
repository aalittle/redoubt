# Plan: Add `redoubt ask` and `redoubt trace`: one question in, a number, its SQL, its rows and a readable trace out

## The problem

Nobody can ask Redoubt a question yet. The parts exist separately: the agent loop, the safe query path, the trace files and the local model recipe tested in the spike. But no command connects them, and nothing loads the hand-made test household into the real database. For example, a person who types "What did I spend on groceries in Q3?" has no command to run. If they did get an answer, they could not read the trace afterwards without opening raw JSON. That JSON can hold model text with terminal escape codes in it, which can rewrite what is shown on screen. Week 2 adds identity and approvals, and it needs a working slice to build on.

## What will be different

After loading the hand-made household with one command, a person runs `redoubt ask "What did I spend on groceries in Q3?"` and gets three things: the total, taken from the query result and never from the model's prose; the SQL that produced it; and the rows. The output also prints a run id. `redoubt trace <run_id>` prints that run as plain text, one line per event: route, each model call, each tool call and result, and the run end, with any terminal control characters removed. If Postgres is stopped, `redoubt ask` says `Database not reachable at <host>:<port>. Is \`docker compose up\` running?`, exits non-zero, and still writes a trace file for the run.

## How it works today

The harness has an agent loop. It sends the question to a model, runs any tool the model calls, sends the result back, and repeats until the model replies in plain text. It writes one JSON line per decision to a trace file, `traces/<date>/<run_id>.jsonl`. Model-written SQL has one permitted path. That path logs in as a read-only role, which for finance is `redoubt_ask` and sees only the `ask` views. It caps the time, rows and bytes, and returns every value as text. Domain code lives in a separate 'pack' (household finance), and the harness may never import it. Today the harness finds the pack only to learn its database migrations and read role. The pack has no tools or agents. There is no provider for the local model (Command R7B on MLX), only spike code that shows how to call it. The hand-made household from the model spike (fictional data, Nov 2025 to Oct 2026) loads only into a separate throwaway spike database. The loop's result does not carry the SQL or the rows a tool produced. Nothing yet strips model control tokens from tool results before they go back into the prompt, which project rule 5 requires.

## The approach

1) **Pack runtime entry point.** A new entry-point group, `redoubt.pack_runtimes`, gives the harness a function from the pack. The harness calls it with a small `PackRuntime`, which holds a `run_query(sql)` callable bound to the pack's read role and today's date. The function returns the pack's `PackSpec`, with its tools and agents. This keeps the database handle out of `ToolContext`, as the design intends. Because the harness owns `run_query`, it can record every SQL and result for display without a new field on the loop's result. I rejected the alternative of changing the existing `redoubt.packs` entry point to return `PackSpec`: that would touch `db setup` and every database test for no gain in this ticket. A short ADR 0011 records this as an amendment to ADR 0007.

2) **Finance pack.** The pack gets an `ask_spending` tool, read-only, whose single argument is `sql`. It calls `run_query` and returns the column names and up to 50 rows to the model. A query error becomes a `ToolError`, so the loop's single repair applies. The pack also gets the `spend_analyst` agent, whose instructions carry today's date so that "Q3" resolves. The prompt is written against the current `ask.transactions` view (`amount` is negative for money out, plus `category` and `posted_on`). Reshaping the view to add `spend` and `quarter` is a separate decision under ADR 0002, which is still proposed.

3) **Hand-made data.** A new pack command, `redoubt demo-data`, carries a copy of the spike's seeded rows (the `spikes/` folder is not importable). It inserts them as integer cents into the real tables through `redoubt_app`, refuses if a household already exists, and leaves `data_origin` at its fail-closed default of `real`.

4) **Local model provider.** A new `providers/mlx_local.py` follows the spike recipe: the tool_use template, a prefilled `<|START_ACTION|>`, temperature 0, and the model directory from `REDOUBT_MODEL_DIR`. It imports `mlx_lm` lazily, so Linux CI and pyright still pass. It raises `ProviderError` if the model is missing.

5) **The ask command.** `redoubt ask` lives in the harness and follows a fixed order:
- Create the run id and trace file first.
- Check that the database is reachable as the read role, with a 3-second connect timeout, before loading the model. On failure, write `run_start`, `error` (where=database) and `run_end` itself, print the §11 message, and exit 1. No retry.
- Otherwise run the loop once, unchanged, so it still makes two model calls.
- Print the number only when the last successful query returned exactly 1 row and 1 column that parses as a decimal. Then print the SQL and up to 500 rows.

For week 1 there is no identity yet. The run uses a fixed local-owner placeholder (the all-zero UUID) and an authorizer that allows only `read` tools, with the reason `week1: read tools only, no capability tokens`, so the trace stays honest. The exit code is 0 only when the run ended `answered` and a query succeeded.

6) **The trace command.** `redoubt trace <run_id>` checks that the argument is a UUID, which rules out path traversal. It finds `<trace root>/*/<run_id>.jsonl`, where the trace root is `REDOUBT_TRACE_DIR` or `traces`. It prints one plain-text line per event.

7) **New `injection.py`, with two functions.**
- `sanitize()` escapes R7B control tokens (`<|` becomes `<\|`) and repeats until nothing changes. The loop calls it on every tool result and tool error before they reach the prompt. This is the minimal choke point that rule 5 needs.
- `plain()` strips C0/C1 controls, ANSI/OSC escape sequences and bidi overrides. Both commands use it for every string they print.

The full pre-check scanner stays in week 2. This is more than the ticket's 1-hour estimate. If the reviewer prefers, the work can be split into four PRs along the sequence below: data, provider, ask, trace.

## Out of scope

- `--as <member>`, real memberships, sessions and capability tokens (week 2); the run uses a fixed local-owner placeholder.
- Memory reads or suggestions, and the `suggest_memory` tool.
- Reshaping `ask.transactions` to add `spend`, `year`, `month` and `quarter` columns (needs ADR 0002 accepted first; separate issue).
- Stopping the loop after one model call to save time; the loop's stop rules are unchanged.
- The deterministic instruction scanner and `injection_check` trace events from technical-design §7 (week 2).
- Web UI (week 3), trace retention sweep, and `redoubt trace schema`.
- Budgets and routing beyond the single local route.

## Files changed

- src/redoubt/cli.py
- src/redoubt/loop.py
- src/redoubt/db/packs.py
- src/redoubt/ask.py (new)
- src/redoubt/trace_view.py (new)
- src/redoubt/injection.py (new)
- src/redoubt/providers/mlx_local.py (new)
- examples/household_finance/pack.py
- examples/household_finance/spend_analyst.py (new)
- examples/household_finance/demo_data.py (new)
- pyproject.toml
- tests/test_ask.py (new)
- tests/test_trace_view.py (new)
- tests/test_injection.py (new)
- docs/technical-design.md
- docs/adr/0011-pack-runtime-entry-point.md (new)
- docs/README.md
- README.md
- CLAUDE.md

## Sequence

1. Add `src/redoubt/injection.py` with `sanitize()` (repeated escaping of R7B control tokens, using `CONTROL_TOKEN`) and `plain()` (strips C0/C1 controls, ANSI/OSC sequences and bidi overrides). Call `sanitize()` in `loop.py` on tool result data and on tool error text before they become a `ToolMessage`.
2. In `src/redoubt/db/packs.py`, add `PackRuntime` (a `run_query` callable and `today`), plus `discover_pack_runtimes()` reading the new `redoubt.pack_runtimes` entry-point group. Each entry is a callable returning a `PackSpec` and is matched to its `PackDb` by name.
3. In the finance pack, add `spend_analyst.py` with the `ask_spending` tool (read effect, `sql` argument, 50 rows to the model, `QueryError` mapped to `ToolError`) and the `spend_analyst` AgentSpec, whose instructions include today's date. Expose `pack.py:runtime_spec` and register it in `pyproject.toml`.
4. Add `examples/household_finance/demo_data.py`: the spike's seeded rows in integer cents, plus `redoubt demo-data`, which inserts them through `redoubt_app` into an empty database. Register it under `redoubt.commands`.
5. Add `src/redoubt/providers/mlx_local.py` (lazy `mlx_lm` import, START_ACTION prefill, temperature 0, `ProviderError` when the model is missing or fails to load).
6. Add `src/redoubt/ask.py`, with `run_ask(question, *, settings, trace_root, today, provider_factory, connect_queries, out, err) -> int`. It creates the run id and trace first and preflights the read role with a 3 s connect timeout. On failure it writes run_start, error and run_end and prints the §11 message. Otherwise it builds the registry, picks the only chat agent (or `--agent`), runs `run_agent` with the week-1 context and read-only authorizer, and prints the run id, number, SQL and rows through `plain()`. It returns 0 only when the run answered and a query succeeded.
7. Add `src/redoubt/trace_view.py` (UUID check, `<root>/*/<run_id>.jsonl` lookup, one `plain()` line per event) and wire `ask` and `trace` subcommands into `cli.py`.
8. Write `tests/test_injection.py`, `tests/test_trace_view.py` and `tests/test_ask.py` (one DB-backed test using `built_settings` plus the demo-data loader).
9. Update technical-design §1a (pack runtime entry point), §3 (tool results sanitized in the loop), §7 (what `sanitize()` covers today) and §11 (preflight before model load). Add ADR 0011 and list it in `docs/README.md`. Add `redoubt demo-data`, `redoubt ask` and `redoubt trace` to the README and to the CLAUDE.md Commands section.

## Acceptance criteria (as checks)

- [ ] "What did I spend on groceries in Q3?" prints a number, the SQL and the rows (fake model, recorded query runner, no database needed). — `uv run pytest tests/test_ask.py::test_groceries_q3_prints_number_sql_and_rows` (expect exit 0)
- [ ] On the hand-made data loaded into a real Postgres, through query isolation as redoubt_ask, the groceries-in-Q3 question prints the correct total, the SQL and the rows. — `REDOUBT_REQUIRE_DB=1 uv run pytest tests/test_ask.py::test_groceries_q3_on_hand_made_data` (expect exit 0, tier 2)
- [ ] The printed number comes from the SQL result, never from the model's prose. — `uv run pytest tests/test_ask.py::test_number_comes_from_sql_not_prose` (expect exit 0)
- [ ] `redoubt trace <run_id>` shows route, model call, tool call, tool result and run end for a run made by `redoubt ask`. — `uv run pytest tests/test_trace_view.py::test_trace_shows_route_model_call_tool_call_tool_result_run_end` (expect exit 0)
- [ ] `redoubt trace` strips terminal control characters from model text, and refuses a run id that is not a UUID. — `uv run pytest tests/test_trace_view.py::test_trace_strips_control_characters tests/test_trace_view.py::test_trace_rejects_run_id_that_is_not_uuid` (expect exit 0)
- [ ] With Postgres unreachable, `redoubt ask` prints the clear message, exits non-zero, writes a trace file with run_start, error and run_end, and never loads the model. — `uv run pytest tests/test_ask.py::test_postgres_down_clear_message_trace_and_nonzero_exit` (expect exit 0)
- [ ] Tool results reach the model's prompt with R7B control tokens escaped, including tokens rebuilt by removing an inner one (rule 5). — `uv run pytest tests/test_injection.py` (expect exit 0)
