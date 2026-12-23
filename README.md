# Redoubt

A local, privacy-first agent harness in Python. It runs on your Mac, uses a local model, and keeps your data on the machine.

The harness is the product. It shows how an agent's memory, identity, model routing, query isolation, token budgets, and human sign-off fit together, and it records every decision in a trace you can inspect. A household finance agent is the worked example: it answers questions about your spending from bank exports that never leave your computer.

## Status

Early development. One question works end to end on a fictional household: `redoubt ask`. Everything else below is tested but not yet joined up.

| Works today | Not yet |
|---|---|
| `redoubt ask` and `redoubt trace`: a question, the answer from the database, a trace | An agent tool that proposes a change: the path is built, no tool uses it yet |
| The agent loop: tools, limits, the one-repair rule, a trace for every run | |
| Database setup: roles, grants, migrations, an audit after each migration | Category suggestions from a model |
| Query isolation: the only path for model-written SQL | Memory |
| `sanitize()`: one path for every string bound for the model | Routing, budgets, the eval suite |
| A deterministic synthetic household generator, and `redoubt import` for bank CSVs | The code-execution sandbox |
| Capability tokens: a run may use only what its member may, and only until it ends | |
| Approvals: `redoubt proposals`, `approve` and `reject` | |
| `redoubt web`: import, categorize, review, ask and read traces in the browser. Its profile switcher is not a login ([runbook](docs/runbook.md)) | |
| Categories from your own rules: `redoubt category`, `rule`, `categorize`, `suggestions`, `correct` | |

**Accuracy is the open question.** On questions written independently of the prompt, the local model wrote correct SQL for 4 of 12. See [docs/spikes/r7b.md](docs/spikes/r7b.md). Don't rely on its answers about real money.

## Setup

You need an Apple Silicon Mac, [uv](https://docs.astral.sh/uv/), and a Docker runtime such as Docker Desktop.

1. **Install the Python environment.**

   ```bash
   uv sync
   ```

2. **Create `.env` with a password for each role.** It is gitignored. This writes random values:

   ```bash
   cp .env.example .env
   ```

   ```bash
   for name in POSTGRES REDOUBT_OWNER REDOUBT_APP REDOUBT_MAINT REDOUBT_ASK; do sed -i '' "s/^${name}_PASSWORD=.*/${name}_PASSWORD=$(openssl rand -base64 24 | tr -d '/+=')/" .env; done
   ```

   Setup refuses to run while any password is still `change-me`.

3. **Start Postgres.** It listens on `127.0.0.1` only.

   ```bash
   docker compose up -d
   ```

4. **Create the roles and the database, then apply migrations.** Safe to run again: a second run changes nothing.

   ```bash
   uv run redoubt db setup
   ```

5. **Generate a fictional household** as bank-format CSV files. No real data.

   ```bash
   uv run redoubt generate --out data/synthetic
   ```

6. **Load the fictional household and ask a question.** Needs the local model (below). `demo-load` only runs on an empty database, and the household it creates is marked synthetic.

   ```bash
   uv run redoubt demo-load
   ```

   ```bash
   uv run redoubt ask "What did I spend on groceries in Q3?"
   ```

   The answer is printed from the database rows, then the SQL, then the model's own summary, labelled as unchecked. `redoubt trace <run_id>` shows every step. Traces go to `~/.redoubt/traces/`.

7. **Run the checks.**

   ```bash
   scripts/check.sh
   ```

   This is what CI runs. Add `--fast` for lint, format and types only, which takes a few seconds.

   Database tests skip themselves, with a reason, if Postgres or `.env` is missing. Set `REDOUBT_REQUIRE_DB=1` to make that a failure instead, so a green run can't hide untested security checks. CI sets it.

### The local model (optional for now)

Only the model tests need it, and they skip without it. The model is Command R7B, 4-bit, about 4.5 GB, stored outside the repo in `~/.redoubt/models/`. A prepare script is planned (#14); until then, see [docs/spikes/r7b.md](docs/spikes/r7b.md) for the download.

**Licence:** Command R7B's weights are under CC-BY-NC 4.0 plus Cohere's acceptable use policy. You may not use them commercially.

## Rules this project keeps

- Real bank exports go only in `data/real/`, which is gitignored. No real financial data in the repo, fixtures, or screenshots.
- No cloud model ever sees real data.
- The model never writes to your data. Every change is a proposal a person approves.

The full list is in [CLAUDE.md](CLAUDE.md).

## Layout

| Path | What it is |
|---|---|
| `src/redoubt/` | The harness. It knows no domain. |
| `examples/household_finance/` | The finance pack: tables, views, the generator. |
| `tests/` | Tests, including the one that keeps the harness from importing a pack. |
| `spikes/` | Throwaway measurement code behind the model decision. |
| `docs/` | The design. Start with [docs/README.md](docs/README.md). |

## How work happens here

Every change goes issue, branch, pull request, review, merge. See [CLAUDE.md](CLAUDE.md).
