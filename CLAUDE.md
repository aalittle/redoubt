# Redoubt

A local, privacy-first agent harness in Python. The harness is the foundation; domain packs (household finance first, in `examples/household_finance/`) supply data and tools; specialist agents are declared on top of a pack and added over time. The harness is the product.

Read before changing anything: `docs/architecture.md`, `docs/technical-design.md`, and the ADRs in `docs/adr/`. The PRD is `docs/prd.md`.

## How we work

Every task goes **issue → branch → pull request → review → merge**. Nothing lands on `main` directly.

1. **One issue per task.** Before starting work, open a GitHub issue using the template in `.github/ISSUE_TEMPLATE/task.md`. A well-written issue says why the work matters, what changes, what is out of scope, and has a "Done when" checklist someone else could verify. Link the design section or ADR it implements. Use a `week-N` label for planned work.
2. **One branch per issue**, named `<type>/<issue>-<short-slug>`, e.g. `feat/7-query-isolation`, `docs/1-issue-pr-workflow`. Types: `feat`, `fix`, `docs`, `test`, `chore`, `spike`.
3. **One pull request per issue**, using `.github/pull_request_template.md`. The body says `Closes #<issue>` so merging closes the issue. Keep PRs small enough to review in one sitting; split the issue if not.
4. **Review before merge.** Andrew reviews and merges every PR. Before asking for review, Claude runs an adversarial self-review (fresh reviewer for security boundaries or published metrics) and lists in the PR what was and was not verified. All checks pass (`scripts/check.sh`).
5. **Close the loop.** Merging closes the issue. Work found along the way becomes a new issue, not scope creep in the current PR.

## Documentation layout

All documentation lives in `docs/`. `docs/README.md` is the index; update it when adding a doc. A decision record needs no row there: the folder is its list.

- `docs/prd.md`: the product requirements. Changes to scope go here (or in `docs/prd-questions.md` with the decision).
- `docs/technical-design.md`: the technical design. Keep it true to the code; a PR that changes behaviour updates it.
- `docs/architecture.md`: processes, trust boundaries, package layout.
- `docs/adr/NNNN-short-title.md`: one architecture decision record per decision, numbered in order, never renumbered. A reversed decision gets a new ADR that supersedes the old one.
- `docs/reviews/`: design and security review logs.
- `docs/spikes/`: spike results with numbers.

## Rules that must never break

Generated Python runs only through `sandbox.py`, on a Mac (ADR 0024). A Go launcher in `runner/` was planned and is not built.

1. **Nothing in `src/redoubt/` imports from `examples/`, and packs don't import each other.** No domain knowledge in the harness. Agents are `AgentSpec`s on top of one pack (ADR 0005). `tests/test_harness_boundary.py` enforces the import rules.
2. **No implicit writes.** Tools have effect `read`, `propose_write`, or `exec`. A `propose_write` tool returns a proposal; only `approvals.approve()` writes, after a human approves.
3. **Generated SQL runs only as its pack's read role** (`redoubt_ask` for finance), through `query_isolation.py`. Never run model-written SQL on the app connection.
4. **No row-level security keyed on session variables for anything model SQL can reach.** Generated SQL can call `set_config`.
5. **Tool results and memory enter the prompt as data**, sanitized by `injection.py` (special tokens stripped). Never paste them into a system or user message.
6. **Every decision emits a trace event** (route, capability check, tool call, proposal, approval, memory read/write, block, error). If it is not in the trace, it did not happen.
7. **No cloud model for real data.** The API route requires member opt-in and `household.data_origin = 'synthetic'`.
8. **No real financial data in the repo**, fixtures, screenshots, or video. Real exports live in `data/real/` (gitignored).
9. **No silent retry loops.** One repair attempt, then stop with a clear message and a trace entry.
10. **Model output and data render as plain text** in the CLI and web UI: no markdown, no HTML, terminal control characters stripped.
11. **Memory text lives only in `memory_entry`.** Proposals, the write log and traces hold an id and a hash.
12. **Security tests call production code paths**, and each must fail when the control is removed. A test that passes for the wrong reason is a bug.

## Stack

Python 3.12, uv, ruff, pyright (strict on `src/` and `examples/`), pytest, pydantic v2, psycopg 3 (no ORM), FastAPI with sync `def` endpoints, mlx-lm, httpx. Postgres 16 in Docker. Next.js static export in `web/`. Go in `runner/`. No LangChain or other agent framework (ADR 0003). New dependencies need a reason in the PR description, and are pinned.

The harness runs natively on the Mac (MLX needs Metal). `compose.yaml` runs Postgres only.

## Commands

(Fill in as they exist.)

```bash
uv sync
docker compose up -d
uv run redoubt db setup     # roles, database, migrations; safe to repeat
uv run redoubt demo-load    # fictional household into an empty database
uv run redoubt import FILE --account NAME [--profile PROFILE] [--kind credit]   # one bank CSV into one account
uv run redoubt category suggest         # the local model proposes categories from what was imported
uv run redoubt category revise ID [--rename OLD=NEW] [--drop NAME]   # change that list before approving
uv run redoubt category add NAME...     # these two propose; approve them to take effect
uv run redoubt rule add PATTERN CATEGORY
uv run redoubt store match NAME STORE   # proposes that two names are one store; also: list, unmatch ID
uv run redoubt store suggest            # the local model looks for names that are one store; each is a proposal
uv run redoubt payments suggest         # the local model says what each regular payment is for; also: list, set, clear
uv run redoubt split add ID CATEGORY AMOUNT   # proposes to file part of a purchase elsewhere; also: find TEXT, list, undo ID
uv run redoubt trip add NAME FIRST-DAY LAST-DAY   # proposes a trip or project; also: find, put, take, list, show, remove
uv run redoubt categorize [--model]     # suggestions from rules, then the local model; changes no transaction
uv run redoubt suggestions [--approve-above 0.9]
uv run redoubt correct TXN CATEGORY
uv run redoubt ask "..." [--as MEMBER]   # --model-sql needs the model in ~/.redoubt/models/
uv run redoubt ask "..." --route api     # Command A: made-up data only, after `redoubt cloud on`
uv run redoubt cloud on|off|status [--as MEMBER]
uv run redoubt budget [--set local|api --session N --month N --for MEMBER] [--as MEMBER]
uv run redoubt memory list|add TYPE TEXT|delete ID|share ID|unshare ID [--as MEMBER]
uv run redoubt session end [--as MEMBER]   # end your sessions and revoke their tokens
uv run redoubt trace <run_id>           # a proposal's id works too
uv run python web/build.py   # builds the page into web/out/; again after any change in web/src/
uv run redoubt web          # the web UI, on http://127.0.0.1:8321
uv run redoubt evals [--suite NAME] [--without-model]   # about 28 minutes with the model
uv run redoubt proposals                # changes waiting for a decision
uv run redoubt approve <id>... [--as MEMBER]   # or: redoubt reject <id>...
uv run pytest               # database tests skip without Postgres; REDOUBT_REQUIRE_DB=1 makes that a failure
scripts/check.sh            # every check CI runs; --fast is lint, format and types only
```

A Stop hook (`.claude/settings.json`) runs `scripts/check.sh --fast` when Claude finishes a turn, and sends a failure back once. It does not run tests, so run `scripts/check.sh` before asking for review.

## Conventions

- Money is integer cents in tables; `ask.*` views expose `numeric(12,2)`. Money out is negative.
- Internal message format is Cohere Chat v2 everywhere; providers translate at the edge.
- Each filled gap or reversed decision gets an ADR in `docs/adr/`.
- Every UI inspector element gets an info disclosure linking to the relevant doc.
- Public docs explain choices on their merits. No job-application or company-targeting framing in the repo.
