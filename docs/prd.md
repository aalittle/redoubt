# Redoubt: PRD

## Summary

A local agent that answers questions about your spending, categorizes transactions, and flags unusual charges, running entirely on your Mac. Bank exports never leave the machine. Underneath it is a small Python agent harness built to show how memory, scoped identity, model routing, sandboxed execution, token budgets, and human sign-off fit together. The harness is the point; the finance agent is the proof that it works on a real problem.

## Decisions (Oct 29, 2026)

1. **Name:** Redoubt. Repo: aalittle/redoubt. The harness is the product; the household finance agent is the example, under examples/household-finance.
2. **Household identity from v1:** users, accounts, and memberships with a role (owner or viewer). Memory and capability tokens hang off the membership.
3. **Repo visibility:** private until the README and eval results exist, then public.
4. **Time:** 8 hours a week, up to 16. Each milestone is one week at 8 hours. Target: public repo by early December 2026.
5. **Go sandbox runner:** in scope, after the Python sandbox works.
6. **Stack mirrors Cohere:** Python with FastAPI, Postgres in Docker, TypeScript and React (Next.js), Dockerfile and compose from week 1. No LangChain. SQLite only for eval fixtures.
7. **Documentation at every turn:** repo docs, ADRs for every filled gap, in-app disclosures on every inspector element, CLAUDE.md files as the build driver.

## Sandbox decision (Oct 30, 2026)

1. **v1 runs no arbitrary generated code.** The agent generates SQL only. It runs against a Postgres role with SELECT grants on the transaction views and nothing else: no memory tables, no token tables, no write path. A 5-second statement timeout and a row limit apply. The database's permission model is the boundary. Call this "query isolation" in the UI and the docs, never "sandbox."
2. **Code execution arrives in week 4, and only with a kernel-enforced sandbox.** The Go runner wraps a seatbelt profile (sandbox-exec) on macOS that denies everything except reading one snapshot file, and a container with networking disabled and a read-only mount on Linux. Time and memory caps on both. The sandbox receives a read-only data snapshot, never database credentials or environment variables.
3. **Escape suite:** 20 hostile programs that try to open a socket, read ssh keys, write a file, spawn a process, read the environment, exhaust memory, and run forever. All must fail, and every failure must appear in the trace as blocked. Results go in the README.
4. **ADR:** "We did not sandbox generated code in v1 because we did not run generated code." One page, with the per-platform definition of sandbox and the rejected options (Python subprocess, WASM).
5. **Interview line:** we added code execution only when we had a real sandbox for it.

**Why a subprocess is not a sandbox.** A child process runs as your user, so it can reach everything your account can. Separating the process changes nothing about its rights.

&#91;embedded content: plain subprocess · inherits files, network, keys, processes\]

**What a sandbox changes.** The same code runs inside a boundary the kernel enforces, so the rules hold even when the code is hostile. The only thing it can touch is the snapshot the harness hands it.

&#91;embedded content: kernel-enforced sandbox · one read-only path\]

## Problem

1. People will not upload bank statements to a cloud model, so the useful AI finance tools are off limits to anyone who cares about privacy.
2. Categorizing transactions by hand is slow, and rule-based tools break on new merchants.
3. Most agent demos hide the harness. Engineers evaluating agent infrastructure want to see the plan, the tool calls, the model choice, the budget, and the sign-off, not just the answer.

## Users

1. **Primary:** one person with CSV or OFX exports from their bank and card accounts, running the agent on an Apple Silicon Mac.
2. **Secondary:** a household of two sharing one set of transactions with different permissions and separate memory.
3. **Audience:** engineers reviewing the harness design, including the Cohere Agent Infrastructure team.

## Goals

1. Answer spending questions from local data with the model offline.
2. Categorize new transactions with a small model and learn from corrections.
3. Never write to the data without a person approving the write.
4. Show every harness decision in the UI as it happens.
5. Ship with synthetic data, so anyone can run the demo in under 10 minutes.

## Non-goals

1. Not a product. No bank connections (no Plaid or screen scraping), no accounts, no hosting.
2. No investment or budgeting advice. Arithmetic on past months is not advice, and is allowed: What if says what a different month would come to over a year. It sets no target, saves nothing, and never says what to do.
3. No cloud model, ever, not even as a fallback.
4. No mobile app in v1.

## Success metrics

1. Categorization accuracy of 90% or better on a labeled synthetic set of 500 transactions, including noisy and unseen merchants.
2. Spend answers a person can check (decided Dec 22, 2026; see `docs/prd-questions.md` question 24). Scored on a held-out set of at least 30 spend questions. A separate author writes the questions, their gold answers (hand-written SQL checked against an independent calculation) and a gold reading for each, without seeing the reader, and commits them before the run. No question is removed after the run; a question the reading cannot express stays in, with gold kind "outside". Numbers match as in the spike scoring (to the cent, sign ignored, rows in any order). The rules for when a shown reading equals the gold reading are written in the scoring script before the run. One deterministic run is gated; if a model takes part in reading, three seeded runs at normal temperature are reported alongside (question 10).
   1. **0 silent wrong answers.** An answer is silently wrong when its number is wrong and the reading shown with it equals the gold reading, so the person has no sign of the mistake. A wrong number under a reading that differs from gold counts as caught only because every field of the reading is always shown, defaults included ("posted only: no").
   2. **At least 90% of the set correct after correcting at most one field** of the shown reading. The scorer plays the person: when the first answer is wrong or declined and its reading differs from gold in exactly one field, it corrects that field once, and the answer that follows must match gold. Two or more wrong fields count as not correct.
   3. **Correct with no correction at least as often as unassisted R7B** (the model writing SQL alone) on the same set, so declining or vague readings cannot pass.
   4. **Reported, not gated:** declines, corrections needed by field, caught answers by the field that differed, and questions the reading cannot express.
3. 0 writes without sign-off across the eval suite.
4. 0 of the injected rows in the synthetic data change the agent's behaviour.
5. 0 cross-member memory reads; 0 viewer writes.
6. 0 escapes across 20 hostile programs in the week 4 sandbox.
7. End-to-end run with networking off, recorded on video.
8. p50 and p95 latency published with the hardware named.

## User stories

1. As a user, I import a CSV export and see transactions deduplicated against what I already have.
2. As a user, I ask "what did I spend on groceries in Q3" and see how it was read (Groceries · 2026-07 to 2026-09 · total), then the number, the SQL that produced it, and the rows behind it. If the reading is wrong, I correct it and ask again.
3. As a user, I see new transactions categorized, correct one, and the agent proposes a rule for next time, which I approve or reject.
4. As a user, I see a flagged charge with a one-line reason and can mark it expected, so it stops flagging.
5. As a user, I can open my memory, see what the agent has learned about me, and delete any line.
6. As a user, I see how much of my token budget this session has used, and the agent tells me when it switches to the small model to save budget.
7. As a second household member, I can ask questions but cannot change categories, and the agent remembers my preferences separately.

## Functional requirements

Tagged Must, Should, or Could. Musts fit the 40-hour plan; Shoulds land if time allows; Coulds wait.

1. **Import \[Must\]:** CSV only. Dedupe per the data model notes. Pair transfers. Store in Postgres.
2. **Ask \[Must\]:** natural language to SQL under query isolation (see the sandbox decision). Before the answer, the person sees how the question was read: what it is about, the period, the kind of answer, and any qualifiers (posted only, a category left out). The SQL is built from that reading, so the reading shown is what ran. The person can correct any part of the reading and ask again. When part of the question cannot be read, the agent declines and says which part, rather than guessing. The answer shows the number, the reading, the SQL, and the rows. A declined question still shows the reading so far, so the person can correct it. Model-written SQL is available only when the person asks for it, and is labelled unchecked.
3. **Sign-off \[Must\]:** every write is a proposal the member approves or rejects. No implicit writes.
4. **Identity \[Must\]:** household members with owner or viewer roles. Short-lived capability tokens per tool and effect, bound to the membership and session. Every write logs who, what, why, and the approval.
5. **Memory \[Must\]:** per-membership typed entries (preference, alias, decision). Confirm before a durable write, log every change, apply retention, let the member view and delete. Never read across members.
6. **Routing \[Must\]:** rules, then local Command R7B, then Command A over the API when opted in, per Hardware and models. Each step records the route and the reason. In Ask, code reads the question and builds the SQL, so no model is on the default path; R7B writes SQL only when the person asks for it.
7. **Budget \[Must\]:** per-session and per-month token caps per membership, a warning at 80%, then degrade from the API to local R7B to rules only, with a visible notice.
8. **Trace \[Must\]:** every run emits a JSON trace: steps, tool calls, model, tokens, approvals, memory reads and writes, blocked actions. A CLI renders it.
9. **Injection defense \[Must\]:** tool results enter the context marked as data, and a check runs before they do.
10. **Evals \[Must\]:** one command runs the suites behind the success metrics and prints the numbers.
11. **Sandbox \[Must, week 4\]:** per the sandbox decision above.
12. **Categorize \[Should\]:** Command R7B proposes a category and confidence; low confidence goes to a review queue. For a household with no categories, it first suggests which ones its transactions need, from a starter list.
13. **Rules \[Should\]:** a correction produces a proposed rule; rules run before any model.
14. **Web UI \[Should\]:** thin React and TypeScript two-pane view over the same trace.
15. **Flag unusual charges \[Could\]:** two checks in code, for a charge made twice and a monthly charge that went up. Each flag has a one-line reason and can be marked as expected.
16. **OFX import \[Could\].**
17. **Expose tools over MCP \[Could\].**
18. **Skills library \[Could\].**

## Surface

1. **CLI first:** import, ask, approve, evals, and a text inspector over the trace. Week 1 ships CLI only.
2. **Local web UI:** at localhost, served by the harness. Chat pane with proposal cards and notices; inspector pane rendering the trace. Every inspector element has an info disclosure that explains the concept and links to the repo doc.
3. **Later:** a chat connector as an optional surface for multi-member identity.

## Constraints

1. Python 3.12 with FastAPI, Postgres in Docker, TypeScript and React (Next.js, static build), MLX for local models, Go for the sandbox runner.
2. Cohere models only, per Hardware and models.
3. No LangChain or agent frameworks. Minimal third-party dependencies, pinned.
4. The harness package holds no finance knowledge; the example supplies tools, skills, taxonomy, and data. Enforced by a test.
5. A synthetic data generator (12 to 24 months, a fictional household, noisy merchants, injected rows) ships in the repo. Real exports live in a gitignored folder only.
6. No real account numbers, balances, or statements in the repo, the demo, or the video.
7. The Cohere trial key is used with synthetic data only.

## Hardware and models

1. **Machine:** MacBook with an Apple M5 and 32 GB unified memory. Latency targets assume this machine.
2. **Decision (Nov 1, 2026): one local model.** Command R7B, 4-bit MLX, about 5 GB, always loaded. Chosen for decode speed on this machine (speed is bound by memory bandwidth over model size, so a 7B model runs several times faster than a 32B one), its SQL strength, and one chat template, one spike, and one eval matrix.
3. **Cohere models only.** Every model call goes to a Cohere model.
4. **Routing across execution types, not model sizes:** rules first (merchant rules and string normalization, no model call), then local Command R7B for everything else, then Command A over the Cohere API only when the member opts in and only with synthetic data. Each step records the route and the reason.
5. **Budget degradation:** API to local R7B to rules only, with a visible notice at each step.
6. **Could, later:** a local 32B model (Command R 08-2024) as an experiment, with a measured before-and-after on accuracy and latency published in the README.
7. **Licence:** Command R7B is open weights under a non-commercial licence (CC-BY-NC). Confirm the exact terms in week 1 and state them in the README.

## Non-functional requirements

1. **Cold start:** first answer within 60 seconds of launch, model load included.
2. **Warm latency:** Ask p50 under 10 seconds and p95 under 20 seconds on the machine above, per round (a correction is a new round). Published with the chip named.
3. **Throughput:** categorize 500 new transactions in under 5 minutes, rules first.
4. **Scale:** synthetic household of up to 10,000 transactions; any generated query returns in under 1 second.
5. **Memory:** peak resident use under 16 GB with the UI open.
6. **Offline:** after a prepare-while-online step, every feature works with networking off. A test asserts no outbound connection during the eval run.
7. **Determinism:** an eval mode with temperature 0 and a fixed seed.
8. **Failure behaviour:** Postgres down, model out of memory, or a malformed tool call each produce a clear message and a trace entry, never a silent retry loop. Model out of memory or unavailable falls back to rules only.
9. **Retention:** traces and logs stay local; 30 days by default, configurable.

## Threat model

1. **Assets:** transactions, per-member memory, the approval and write log, capability tokens.
2. **Adversaries in scope:** text inside imported data (a merchant name can carry instructions), model output in general, and a viewer member trying to act as an owner through the agent.
3. **Out of scope:** an attacker with a shell on the Mac, physical access, and compromised dependencies beyond version pinning. Real authentication is out of scope for a laptop-local reference harness; a profile switcher with a signed session cookie stands in for it.
4. **Controls:** tool results are marked as data and never as instructions; writes need a capability for that tool and effect plus a human approval; generated SQL runs under a read-only role; memory reads are scoped to the active membership; code execution only inside the week 4 sandbox.
5. **Tests:** injected rows in the synthetic data, a viewer attempting owner writes, cross-member memory reads, and the sandbox escape suite.

## Data model notes

For the technical lead to turn into a schema.

1. **Identity:** household, user, membership (owner or viewer). Memory, tokens, and budgets hang off the membership.
2. **Money:** account, transaction (signed amount, posted or pending, raw and normalized description, transfer pair id), category (starter taxonomy of about 20), rule.
3. **Control:** proposal (a pending write), approval, capability token (membership, tool, effect, expiry), memory entry (membership, type, retention, source run).
4. **Observability:** run, step (the trace), budget ledger.
5. **Edges:** pair transfers so they do not double count; refunds are negative amounts; pending transactions change description on posting, so dedupe uses account, date, amount, and normalized description, plus a fuzzy pass.

## Open questions

1. **Does Command R7B emit reliable tool calls and valid SQL through MLX?** Answered by the week 1 spike. Owner: technical lead. If not, the fallback is constrained decoding to a JSON schema for tool calls.
2. **Resolved:** single local model on an Apple M5 with 32 GB. OFX is a Could. The inspector ships as CLI in week 1 and thin React in week 3.

## Milestones

1. **Week 1:** tool-calling spike first (Command R7B emits valid tool calls and SQL through MLX; memory and latency measured; go or no-go on the model). Then the synthetic generator with injected rows, CSV import into Postgres, CLI ask under query isolation, JSON trace, Docker compose, and the prepare-while-online script.
2. **Week 2:** household identity, capability tokens, sign-off, per-member memory, injection defense. Categorization and rules if time allows.
3. **Week 3:** routing and budgets, eval suite with first numbers, thin React UI over the trace.
4. **Week 4:** Go sandbox runner (seatbelt on macOS, container on Linux), escape suite, first code-execution tool.
5. **Week 5:** README with the architecture diagram and eval results, ADRs, in-app disclosures, 2-minute offline demo video, repo public.

## Brief for the technical lead

Produce a design in docs/ in the repo, as markdown, before week 1 coding starts. Budget about 4 hours.

1. **Architecture diagram:** processes, data stores, and trust boundaries, including the Go runner.
2. **Package layout:** the harness package and examples/household-finance, with the import rule that keeps finance knowledge out of the harness and the test that enforces it.
3. **Schema:** from the data model notes above, with migrations.
4. **Agent loop contract:** message shapes matching Cohere Chat v2, the tool definition format with effect and scope, max steps, stop conditions, and failure recovery.
5. **Model provider interface:** one interface for MLX and the Cohere API, the chat template the local path renders, and the routing policy table.
6. **Capability token format** and the approval flow, end to end.
7. **Trace schema:** the JSON every run emits, which the CLI and the React inspector both render.
8. **Memory design:** types, scoping, retention, confirmation before durable writes.
9. **ADRs:** query isolation versus sandbox, single local model, no agent framework, household auth stand-in.
10. **Root CLAUDE.md and per-directory CLAUDE.md files.**
11. **Week 1 task breakdown,** with the tool-calling spike first and a go or no-go on Command R7B.

Out of scope for the design: visual design of the UI beyond the two-pane layout.

The adversarial review of Oct 29 is folded into the sections above.
