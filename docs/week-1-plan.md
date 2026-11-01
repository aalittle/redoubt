# Week 1 plan

Budget: 16 hours (decided Nov 1). The spike comes first because every later task assumes R7B works.

**Re-estimated after review (Nov 1): about 25 hours of work against a 16-hour budget.** The first plan (14.5 h) underestimated the spike, the harness skeleton under strict type checking, and the database roles. Everything above the cut line is about 16 hours. Below it, the generator, CSV import, and prepare script move to the start of week 2. That means the PRD's week 1 milestone does not fully land in week 1. Decided Nov 1: accept the slip (prd-questions.md #23).

| # | Task | Est. | Done when |
|---|---|---|---|
| 0 | Setup: `git init`, private GitHub repo, `uv init`, ruff + pyright + pytest wired, `compose.yaml` (Postgres 16 with a memory limit), `.gitignore` | 1.5 h | `uv run pytest` passes an empty test; `docker compose up -d` gives a database |
| 1 | **Spike:** download the 4-bit MLX weights, load with mlx-lm, read the chat template, print a rendered prompt | 1 h | A script prints a rendered prompt and a raw generation |
| 2 | **Spike:** `v2_to_template()` translator and output parser, with golden-prompt tests (technical-design §4) | 2 h | Golden tests pass; one tool call round-trips |
| 3 | **Spike:** hand-made dataset in the final `ask.*` shape, 20 questions with gold SQL; measure tool-call validity, SQL correctness, latency with production-sized prompts, peak memory | 3 h | Numbers in `docs/spikes/r7b.md`; **go / no-go** per ADR 0002 |
| 4 | Harness skeleton: `messages.py`, `tools.py`, `agents.py` (AgentSpec, PackSpec, registry checks), `trace.py`, `loop.py` with stop conditions | 4 h | Loop runs with a fake provider in tests; boundary test passes |
| 5 | `redoubt db bootstrap` (roles, idempotent), migration runner, harness + example `0001` migrations, grants | 2.5 h | Fresh database builds from zero with one command, twice in a row |
| 6 | `query_isolation.py`: `prepare=True`, subquery wrap, server-side cursor, client timer, rollback + `DISCARD ALL`; the core tests (two statements, timeout, rollback, row cap) | 2 h | Core isolation tests pass through the production function |
| 7 | Thin `redoubt ask` end to end on the hand-made data; `redoubt trace <run_id>` text view | 1 h | A spend question returns number, SQL, rows, trace |
| — | **Cut line.** Below here moves to week 2. | | |
| 8 | Remaining isolation tests (wide values, memory growth, function surface) | 1 h | Full §6 test list passes |
| 9 | Synthetic generator v0: 12 months, 1 household, 3 accounts, noisy merchants, 10 injected rows, frozen "today", seed | 2.5 h | `redoubt generate` writes a CSV and sets `data_origin='synthetic'` |
| 10 | CSV import: profiles, normalize, dedupe with occurrence index, pending supersede, one-to-one transfer pairing, `import_batch` | 3 h | Importing the same file twice adds 0 rows; two same-day coffees both survive |
| 11 | `scripts/prepare.sh`: download weights, show licence, pull Postgres image, `uv sync` | 0.5 h | Run once online, then everything works with Wi-Fi off |

## Per-directory CLAUDE.md files

Create each one when its directory is created, not before:

- `src/redoubt/CLAUDE.md`: no finance words or imports; tools only via registry; every side effect is a proposal; every decision emits a trace event; every model-bound string goes through `injection.sanitize()`; MLX only on the model thread.
- `examples/household_finance/CLAUDE.md`: money in integer cents; money out negative; the `ask.*` views are the only model-visible surface; generator must never use real data.
- `runner/CLAUDE.md` (week 4): never pass env vars or credentials to the child; escape tests are scored on effects, not exit codes.
- `web/CLAUDE.md` (week 3): renders the trace schema only; model and data text as plain text, never markdown or HTML; strict CSP; every inspector element has a disclosure.
