# ADR 0003: No agent framework

Status: accepted, Oct 29, 2026 (written up Nov 1)

## Decision

No LangChain, LlamaIndex, or similar. The agent loop, tool registry, provider interface, and trace are written in this repo.

## Why

- **The harness is the product.** The point is to show memory, identity, routing, budgets, and sign-off fitting together. A framework would hide exactly those parts.
- **Control over the boundary.** Capability checks and "no write without a proposal" must sit between the model and every tool. Frameworks add their own tool-calling paths that are easy to bypass by accident.
- **Small dependency surface.** The threat model accepts dependency risk only up to version pinning. Fewer dependencies, smaller risk.
- **The loop is small.** A clear agent loop is a few hundred lines. The hard parts (policy, trace, evals) are ours either way.

## Cost

We write our own message types, retries, and template handling, and we own the bugs. Mitigated by keeping Cohere Chat v2 shapes as the one internal format, so the API path is a thin translation.
