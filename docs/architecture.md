# Redoubt: Architecture

Status: draft, Nov 1, 2026. Companion to [technical-design.md](technical-design.md). Open questions on the PRD are in [prd-questions.md](prd-questions.md); this design takes a default for each and says so.

## One-paragraph version

Redoubt is one Python process on your Mac (the **harness**) plus one Postgres container. The harness loads the local model with MLX on one dedicated thread, runs the agent loop, checks every tool call against capability tokens, and writes a trace for every run. In weeks 1 and 2 the CLI runs the harness in-process. `redoubt web` is a second, long-running harness process that serves the web UI on localhost (ADR 0015); the CLI still runs on its own. Once the web UI needs the model, one process has to hold it, and the CLI will talk to that one. The harness is a foundation that knows no domain. **Domain packs** (household finance first) add data and tools, and **agents** are declared specialists built on one pack's tools, added over time (ADR 0005). Generated SQL runs through a separate, read-only Postgres role per pack. From week 4, generated code runs in a separate Go program (the **runner**) that wraps a kernel sandbox and only ever sees a read-only snapshot file.

## The constraint that shapes everything: MLX cannot run in Docker

MLX uses Apple's Metal GPU. Docker on macOS runs containers inside a Linux VM with no Metal access. So the harness must run **natively on the host**, not in a container.

What this means for "Dockerfile and compose from week 1":

- `compose.yaml` runs Postgres (and only Postgres) for normal use.
- A `Dockerfile` for the harness exists, but the containerised harness can only run in **rules-only** or **Command A over the API** mode. It is useful for CI and for the Linux sandbox path, not for the demo.
- The README must say this plainly, or a reviewer will try `docker compose up` and wonder where the model went.

## Processes and trust boundaries

```mermaid
flowchart LR
  subgraph host["Your Mac (trusted: your user account)"]
    direction LR
    cli["CLI\nredoubt ask / import / approve / trace"]
    web["Web UI\nNext.js static build\nserved by the harness"]

    subgraph harness["Harness process (Python 3.12, FastAPI)"]
      loop["Agent loop"]
      router["Router\nrules → classifier → local R7B → Command A"]
      mlx["MLX provider\nCommand R7B 4-bit"]
      authz["Capability check\n+ approval queue"]
      tools["Tool registry\n(supplied by the example)"]
      trace["Trace writer"]
    end

    runner["Go runner (week 4)\nsandbox-exec profile"]
    snap[("Snapshot file\nread-only, per run")]
    traces[("traces/*.jsonl\nlocal, 30-day retention")]
  end

  subgraph docker["Docker (Postgres 16)"]
    db_app[("redoubt_app role\nfull schema")]
    db_ask[("redoubt_ask role\nSELECT on ask.* views only")]
  end

  cohere["Cohere API\nCommand A\n(opt-in, synthetic data only)"]

  cli --> harness
  web --> harness
  loop --> router --> mlx
  router -. opt-in .-> cohere
  loop --> authz --> tools
  tools -- writes, after approval --> db_app
  tools -- generated SQL --> db_ask
  tools -- generated code --> runner
  runner --> snap
  loop --> trace --> traces
```

Trust boundaries, from most to least trusted:

| Boundary | What is on the inside | What stops it crossing |
|---|---|---|
| B1: your user account | Everything on the Mac | Out of scope (threat model 3) |
| B2: harness code vs model output | Harness code is trusted; anything the model emits is not | Tool registry validates every call; capability check; human approval for writes |
| B3: generated SQL | Runs as `redoubt_ask` | Postgres grants: `SELECT` on `ask.*` views only, plus query isolation (one statement, read-only transaction, timeouts), because no grant can stop a role changing its own settings. See technical-design §2. |
| B4: generated code (week 4) | Runs in the Go runner's child | Kernel sandbox (seatbelt on macOS, no-network container on Linux) |
| B5: imported data | Merchant names, memos | Marked as data in the prompt, pre-check, and it can never trigger a write on its own (B2 still applies) |
| B6: viewer vs owner | Viewer's session | Capability tokens are minted per role; viewer gets no household-write capabilities; memory targets come from the proposal row, not the payload |
| B7: other websites in your browser | Any page you visit can send requests to localhost | Host allowlist (blocks DNS rebinding), Origin + CSRF checks, plain-text rendering, strict CSP (technical-design §7a) |

The point of drawing it this way: **the model is never the security boundary.** The controls on data (approval, grants, sandbox) hold even if the model is fully hijacked by an injected merchant name. They do **not** stop a hijacked model from giving a wrong answer with matching SQL, or from writing a persuasive proposal reason. The evals measure those directly (technical-design §7).

## Package layout

```
redoubt/
├── CLAUDE.md                      # build driver, public
├── CLAUDE.local.md                # personal notes, gitignored
├── pyproject.toml                 # one uv project, two packages
├── compose.yaml                   # Postgres only
├── Dockerfile                     # harness, rules-only / API mode
├── docs/
│   ├── prd.md  architecture.md  technical-design.md  prd-questions.md  week-1-plan.md
│   └── adr/
├── src/redoubt/                   # THE HARNESS. No domain knowledge.
│   ├── agents.py                  # AgentSpec, PackSpec, registry checks
│   ├── loop.py                    # agent loop, stop conditions
│   ├── messages.py                # Cohere Chat v2 shapes (pydantic models)
│   ├── tools.py                   # Tool definition, registry, effect/scope
│   ├── providers/
│   │   ├── base.py                # ModelProvider protocol, request and response shapes
│   │   ├── r7b_template.py        # Chat v2 <-> R7B template and output (no MLX import)
│   │   ├── mlx_local.py           # Command R7B via mlx-lm
│   │   ├── cohere_api.py          # Command A via httpx
│   │   └── rules.py               # "no model" provider
│   ├── routing.py                 # policy table, budget-driven degradation
│   ├── budget.py
│   ├── members.py                 # who is acting, and their role
│   ├── sessions.py                # open, join and end a session
│   ├── capabilities.py            # token mint / check / renew / revoke
│   ├── access.py                  # one run's tokens, and storing what it proposes
│   ├── signing.py                 # per-machine key, derived subkeys
│   ├── approvals.py               # proposals, approve / reject
│   ├── memory.py
│   ├── injection.py               # sanitize(), strip_controls(), the scanner
│   ├── query_isolation.py         # runs SQL as the pack's read role
│   ├── trace.py                   # trace schema + writer
│   ├── db/                        # roles, migration runner, pack discovery; pool to come
│   │   └── migrations/0001_init.sql ...
│   ├── cli.py                     # `redoubt` command
│   └── api/                       # FastAPI app for the web UI
├── examples/household_finance/    # A DOMAIN PACK. All finance lives here.
│   ├── pack.py                    # found through an entry point; today PackDb, later PackSpec
│   ├── agents/                    # spend_analyst.py, categorizer.py (AgentSpecs)
│   ├── tools.py                   # ask_spending, suggest_category, propose_rule, ...
│   ├── taxonomy.py                # ~20 categories
│   ├── importers/csv.py           # dedupe, transfer pairing
│   ├── generator/                 # synthetic household + injected rows
│   ├── migrations/                # finance tables + ask.* views
│   └── evals/                     # gold SQL, labeled set, suites
├── runner/                        # Go sandbox runner (week 4)
│   ├── main.go
│   ├── profiles/macos.sb
│   └── escape-suite/
├── web/                           # Next.js, static export
└── tests/
    └── test_harness_boundary.py   # enforces the import rule
```

Note: the PRD writes `examples/household-finance` with a hyphen. Python cannot import a package with a hyphen in its name, so the directory is `household_finance`. Small, but it is the kind of thing that costs an hour in week 1.

### The import rule and the test that enforces it

Rule: **nothing under `src/redoubt/` may import from `examples/`, and no pack imports another pack**. Packs import the harness, never the reverse. The harness learns about packs, tools, and agents only through registration at startup.

The test (`tests/test_harness_boundary.py`) walks every `.py` file under `src/redoubt/`, parses it with Python's built-in `ast` module, and fails if any `import` or `from ... import` names `examples` or `household_finance`. No third-party linter needed.

A second, softer check scans harness source and SQL migrations for a short list of finance words (`transaction`, `merchant`, `category`, `amount`, `account_number`). It reports matches with file and line. It can be allowlisted per line, because the word "transaction" also means a database transaction. The import test is the real guarantee; the word scan catches drift.

The harness migrations hold only harness tables (identity, control, observability). Finance tables and the `ask.*` views live in the example's migrations, which the harness runs because the example registers them.

## How a request flows

`redoubt ask "what did I spend on groceries in Q3" --as alex`

1. CLI resolves the member `alex` to a membership and opens a session. The harness mints short-lived capability tokens for that membership's role (owner gets `read` and `propose_write` tools; viewer gets `read` only).
2. The router picks a route. For a spend question: no rule matches, so local R7B. It records `route=local, reason=no_rule_match`.
3. The loop sends the message, tool definitions, and the member's memory (scoped to this membership, as a document) to the model.
4. The model emits a tool call `ask_spending(sql=...)`. The registry validates arguments against the tool's JSON schema, then checks the capability token for `(ask_spending, read)`.
5. `query_isolation` runs the SQL as `redoubt_ask` inside a read-only transaction with a 5-second timeout and a 501-row, 1 MB cap.
6. The rows go through `injection.check_data()`: control tokens escaped, control characters stripped, fields scanned, then inserted into the context as a tool result.
7. The model writes the answer. The loop stops (model returned text, no tool calls).
8. Output: the number, the SQL, the rows. The trace file has every step.

A write follows the same path until step 4, where the tool's effect is `propose_write`. The tool does not write. It creates a **proposal** and the loop ends with "waiting for approval". `redoubt approve <id>` (or the UI card) applies it, logging who, what, why, and the approval.

## Where each PRD requirement lives

| PRD item | Module(s) |
|---|---|
| Import (Must) | `examples/household_finance/importers/csv.py` |
| Ask (Must) | `query_isolation.py` + example tool `ask_spending` |
| Sign-off (Must) | `approvals.py`, `tools.py` (effect = propose_write forces a proposal) |
| Identity (Must) | `members.py`, `sessions.py`, `capabilities.py`, `access.py` |
| Memory (Must) | `memory.py` (memory writes are proposals too) |
| Routing / Budget (Must) | `routing.py`, `budget.py` |
| Trace (Must) | `trace.py`, `cli/trace.py` |
| Injection defense (Must) | `injection.py` |
| Evals (Must) | `examples/household_finance/evals/`, `redoubt evals` |
| Sandbox (week 4) | `runner/`, harness tool type `code_exec` |
