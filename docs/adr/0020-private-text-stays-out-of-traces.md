# ADR 0020: After reading private text, prose is hashed and quotes are blanked

Status: proposed (#31)

## Context

`CLAUDE.md` rule 11 says memory text lives only in `memory_entry`. The harness kept its own fields clean, but the model could repeat a note or a `sensitive` tool's result later, in its plan, an argument, or its answer. All of those are traced. A crash could quote it too. So could a database error.

No filter can recognise a paraphrase. A rule that hashes everything can, but it leaves a trace that explains nothing, and one saved preference would do that to every later run.

## Decision

Private text is a member's memory, and what a `sensitive` tool was given or returned. Two rules apply once a run has met any:

1. **Prose is hashed.** The model's plan, raw output and answer, for the rest of the run. Prose is where a paraphrase would be. The person still sees the answer; only the trace holds a hash.
2. **Everything else is searched for quotes**, in `TraceWriter.emit`, so a new event can't forget it. Two words in a row from a private text are a quote, or a whole one-word text. Each is replaced by `[private]`. Case, punctuation, underscores and how Unicode spells an accent don't count. In Japanese, Chinese and Thai, each letter counts as a word. SQL therefore stays readable around the gap.

A crash in such a run leaves only the exception's type.

Not searched: words from a fixed set, such as a stop reason, and `user_input`.

## Alternatives

- **Search only.** Recommended in #31. It misses every paraphrase in the plan and the answer, which are the likeliest places for one.
- **Hash everything after private text.** No leak, and nothing to inspect.
- **Match only whole notes.** A model rarely quotes a whole note. It uses the name in it.

## Consequences

- **A paraphrase in a tool's arguments still reaches the trace.** So does a single word from a longer note, or a word spelled out letter by letter. Deleting a memory can't promise more than this.
- The member's own question is kept as typed. If they told the agent the fact in a question, the trace of that question holds it until the trace is deleted.
- Two numbers that could be part of a date or a time are not a quote. So a phone number written in groups of two digits gets past, and so does a number whose digits are grouped another way.
- Two ordinary words can match by chance, and a harmless phrase is then blanked.
- A `sha256` of a short answer can be guessed by trying candidates. It shows whether two texts are the same. It is not encryption.
