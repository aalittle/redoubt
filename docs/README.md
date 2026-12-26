# Redoubt docs

Start with the PRD, then the architecture, then the technical design.

| Doc | What it is |
|---|---|
| [prd.md](prd.md) | Product requirements |
| [prd-questions.md](prd-questions.md) | Questions on the PRD and the decisions taken |
| [architecture.md](architecture.md) | Processes, trust boundaries, package layout |
| [technical-design.md](technical-design.md) | Schema, agent loop, providers, tokens, isolation, memory, trace, evals |
| [evals.md](evals.md) | What `redoubt evals` measured, misses included |
| [week-1-plan.md](week-1-plan.md) | Week 1 tasks and estimates |
| [runbook.md](runbook.md) | For the owner: start it, import, categorize, review and ask |
| [reviews/](reviews/) | Design and security review logs |
| [spikes/r7b.md](spikes/r7b.md) | Command R7B on MLX: load, format, speed, memory, go/no-go results, the views-and-checker spike (#26), reading the question in code (#57), and a local classifier for reading the question (#59) |
| [spikes/reading.md](spikes/reading.md) | Showing the reading (#66): held-out results against the drafted metric 2 |
| [spikes/split-special-tokens.md](spikes/split-special-tokens.md) | Why `split_special_tokens=True` does not replace escaping |

## Architecture decision records

One file for each decision, in [`adr/`](adr/), in order of number. The file's name says what was decided, and the line under its title says whether it still holds. There is no list to add to here, because pull requests that are open at once would all change the same line.
