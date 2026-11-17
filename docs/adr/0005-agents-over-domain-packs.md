# ADR 0005: Agents are declared specs on top of domain packs

Status: accepted, Nov 1, 2026

## Context

Redoubt should be a foundation that specialist agents are added to over time. The first design had a harness and one example that handed it a set of tools. "The agent" was not a thing you could name, scope, budget, or evaluate on its own.

Decisions taken (Nov 1):

- Future agents are **mostly household domains** (finance first; later things like meal planning, home maintenance, travel). "Household" stays a harness concept.
- Agents are **independent for now.** One agent per run, chosen by the member or a simple rule. Delegation between agents is designed for, not built.
- Memory is **per agent, with opt-in sharing** of specific types across a member's agents.

## Decision

Three layers, each depending only on the one below:

| Layer | What it is | Supplies | Example |
|---|---|---|---|
| **Harness** | The foundation. Knows nothing about any domain. | Loop, providers, routing mechanism, identity, capabilities, approvals, memory store, trace, budgets, query isolation, sandbox | `src/redoubt/` |
| **Domain pack** | Data and abilities for one domain | Tables and migrations, a read-only view schema, tools, proposal apply functions, importers, synthetic data, eval fixtures | `examples/household_finance/` |
| **Agent** | A declared specialist built from one pack's tools | Instructions, allowed tools, routing policy, memory types, budget, mode, eval suite | `spend_analyst`, `categorizer`, later `anomaly_watcher` |

An agent is mostly **configuration**, not code. Adding a new specialist to an existing pack should usually mean writing one `AgentSpec` and its evals, with no harness change.

## Rules

1. The harness imports no pack. Packs do not import each other. Both enforced by `tests/test_harness_boundary.py`.
2. An agent may only use tools from its own pack, plus the harness's built-in tools (memory). The registry rejects an `AgentSpec` that names anything else at startup.
3. Capability tokens are minted per **(membership, agent, tool, effect)**. The categorizer cannot call memory tools even if the member running it could.
4. Each pack gets its **own read role** for generated SQL (`redoubt_read_<pack>`) with `SELECT` on that pack's view schema only. A finance agent's SQL cannot read a future meal-planning pack's views. Finance keeps the earlier name, `redoubt_ask` (technical-design §1a).
5. Memory entries carry an `agent` value. `null` means shared across the member's agents. Only types a pack marks `shareable` (e.g. `preference`) may be written as shared. The member chooses when approving.
6. Every run, proposal, token, budget row, and trace records which agent it belongs to.

## Not now, but designed for

**Delegation.** If agents later hand work to each other, it becomes a tool with a new effect, `delegate`. The calling agent gets a capability for "call agent X", the child run gets its own tokens (never more than the parent's), and its trace links to the parent's. Nothing in v1 blocks this.

## Rejected

- **One big agent with all tools.** Simple, but no least privilege, no per-specialist evals, and a prompt that grows with every domain.
- **Router agent plus specialists in v1.** Impressive, but adds an injection path (the router can be talked into picking the wrong specialist) and real schedule time.
- **Rename "household" to "workspace".** Not needed while agents serve households. Revisit if a non-household agent appears.

## Cost

About 2 to 3 extra hours across weeks 1 and 2: the `AgentSpec` type and registry checks, per-agent token minting, one more column in a few tables, and per-pack read roles.
