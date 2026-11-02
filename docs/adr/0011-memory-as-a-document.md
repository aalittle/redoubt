# ADR 0011: Memory enters the prompt as a document, not in the system message

Status: accepted, pending the owner's review (`docs/prd-questions.md` #25)

## Context

The design disagreed with itself. Section 7 said memory is "never placed in the system message". Section 8 said up to 20 entries go "in the system message, inside a marked block". `CLAUDE.md` rule 5 says memory never goes in a system or user message.

Memory can carry an injection if a member once approved a bad suggestion. R7B's template treats the first system message as a "Developer Preamble" that outranks everything else, so that is the worst place for it.

## Decision

Memory enters as a document in a tool-call turn the harness writes, right after the question: an assistant message calling `read_member_notes`, then a tool message with the notes. `run_agent(memory=...)` builds it. Text goes through `injection.check_data()` with `private=True`, so a flagged note leaves only a hash in the trace.

`read_member_notes` is not a real tool. No handler sits behind it, it is not in the tool list, and a model that tries to call it gets the usual unknown-tool repair. Its call id is reserved, so a reply can't reuse it.

## Alternatives

- **System message, marked block (the old section 8).** Simple, and the model reliably uses it. But it gives possibly hostile text the highest rank in the prompt, and it breaks rule 5.
- **A real memory-read tool the model chooses to call.** Clean, but the model can forget to call it, and then a member's preferences are silently ignored.

## Consequences

- Memory has only the rank of tool output, so a model may follow it less reliably than a system instruction. Nobody has measured this. The memory eval should.
- R7B's template wraps tool results in a system-token turn. Placement alone is not a defense there, so sanitizing is still what stops control tokens.
- Nothing calls `run_agent(memory=...)` yet: the memory store is later week 2 work. It must not until #31 is settled: the fresh review showed a note the model quotes reaches the trace through the plan, a tool's arguments, and the answer. That breaks `CLAUDE.md` rule 11, and only flagged notes are hashed today.
