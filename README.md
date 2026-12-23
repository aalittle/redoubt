# Redoubt

A local, privacy-first agent harness in Python. It runs on your Mac, uses a local model, and keeps your data on the machine.

The harness is the product. It shows how an agent's memory, identity, model routing, query isolation, token budgets, and human sign-off fit together, and it records every decision in a trace you can inspect. A household finance agent is the worked example: it answers questions about your spending from bank exports that never leave your computer.

## Status

Everything below works on a fictional household. It has not been used on a real one yet.

| Part | How to try it |
|---|---|
| Questions about spending, answered from the database, with the reading shown so you can correct it | `redoubt ask`, or the page |
| A trace of every decision in a run | `redoubt trace <run_id>` |
| Import bank CSVs, and get a list of categories suggested from what you imported | `redoubt import`, `redoubt category suggest` |
| Suggest a category for each transaction, from your rules or the local model | `redoubt categorize` |
| Changes that wait for a person | `redoubt proposals`, `approve`, `reject` |
| Notes about a member, each one approved by them | `redoubt memory` |
| Model routing and token budgets. The cloud model is off by default, and never sees real data | `redoubt cloud`, `redoubt budget` |
| The page in your browser. Its profile switcher is not a login ([runbook](docs/runbook.md)) | `redoubt web` |
| The measurements | `redoubt evals`, and [docs/evals.md](docs/evals.md) |

**Not built, or not shown to work:** an agent that uses the sandbox for Python the model writes (the sandbox itself is built and tested, on a Mac only: [ADR 0024](docs/adr/0024-a-python-launcher-for-the-sandbox.md)), the Go launcher for it, and the small classifier of ADR 0006. The cloud route has been tested only against a stand-in for the API.

**Check answers before you rely on them.** The local model alone often writes wrong SQL that looks right. That is why code reads the question first and shows you its reading. [docs/evals.md](docs/evals.md) has the numbers, misses included.

## Setup

You need an Apple Silicon Mac, [uv](https://docs.astral.sh/uv/), and a Docker runtime such as Docker Desktop.

1. **Download everything, once, while online.** This shows the model's licence and the download size (4.54 GB) and asks before it starts. It also gets the Python packages, the Postgres image and the page's packages.

   ```bash
   scripts/prepare.sh
   ```

   From here on, nothing needs the network. The model is Command R7B, 4-bit, kept outside the repo in `~/.redoubt/models/`. **Its weights are under CC-BY-NC 4.0 plus Cohere's acceptable use policy. You may not use them commercially.**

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

4. **Create the roles and the database, then apply migrations.** Safe to run again. Run it after every update too: `ask` and `web` refuse to start on a database that is out of date.

   ```bash
   uv run redoubt db setup
   ```

5. **Generate a fictional household** as bank-format CSV files. No real data.

   ```bash
   uv run redoubt generate --out data/synthetic
   ```

6. **Load the fictional household and ask a question.** `demo-load` only runs on an empty database, and the household it creates is marked synthetic.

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
