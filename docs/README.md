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

| ADR | Decision |
|---|---|
| [0001](adr/0001-query-isolation-not-sandbox.md) | Query isolation in v1, not a sandbox |
| [0002](adr/0002-single-local-model.md) | One local model, Command R7B 4-bit via MLX |
| [0003](adr/0003-no-agent-framework.md) | No agent framework |
| [0004](adr/0004-household-auth-stand-in.md) | Household auth stand-in |
| [0005](adr/0005-agents-over-domain-packs.md) | Agents are declared specs on top of domain packs |
| [0006](adr/0006-local-classifier-tier.md) | A local classifier tier for categorization |
| [0007](adr/0007-packs-found-through-entry-points.md) | The harness finds packs through entry points |
| [0008](adr/0008-role-passwords-as-scram-verifiers.md) | Role passwords reach Postgres only as SCRAM verifiers |
| [0009](adr/0009-query-isolation-text-values-two-steps.md) | Generated SQL runs in two steps and returns every value as text |
| [0010](adr/0010-trace-maps-to-opentelemetry.md) | The trace maps onto OpenTelemetry spans, without the OpenTelemetry SDK (proposed) |
| [0011](adr/0011-memory-as-a-document.md) | Memory enters the prompt as a document, not in the system message |
| [0012](adr/0012-show-the-reading.md) | Ask shows its reading of the question and builds the SQL from it |
| [0013](adr/0013-import-transfers-and-origin.md) | Import pairs only transfers that say so, and never mixes real and synthetic data (proposed) |
| [0014](adr/0014-stored-proposals-are-fixed.md) | A stored proposal can't be edited, and every decision has its own trace (proposed) |
| [0015](adr/0015-local-web-server.md) | The web server has one guard, and packs offer screens as data (proposed) |
| [0016](adr/0016-categories-left-out-of-totals.md) | A category can be left out of totals, and every answer says so (proposed) |
| [0017](adr/0017-promises-report-what-they-cannot-check.md) | The three promises report what they could not check (proposed) |
| [0018](adr/0018-an-import-is-a-run.md) | An import is a run, and a change shows the step that proposed it (proposed) |
| [0019](adr/0019-a-token-is-for-one-run.md) | A token is for one run, and storing a proposal checks it again (proposed) |
| [0020](adr/0020-private-text-stays-out-of-traces.md) | After reading private text, prose is hashed and quotes are blanked (proposed) |
| [0021](adr/0021-memory-is-written-by-its-member.md) | A note is saved only by its member, and a separate agent suggests them (proposed) |
| [0022](adr/0022-the-router-only-steps-down.md) | The router is asked before every call, and only steps down (proposed) |
| [0023](adr/0023-the-categorizer-has-no-tools.md) | The categorizer has no tools, and its guesses have no score (proposed) |
| [0024](adr/0024-a-python-launcher-for-the-sandbox.md) | The sandbox's launcher is Python for now, not Go (proposed) |
| [0025](adr/0025-accept-the-memory-a-huge-error-takes.md) | Accept the memory a huge database error can take (proposed) |
| [0026](adr/0026-suggested-categories-come-from-a-fixed-list.md) | Suggested categories come from a fixed list, as one proposal (proposed) |
| [0027](adr/0027-review-by-store.md) | The review queue goes store by store, and a correction proposes one rule (proposed) |
| [0028](adr/0028-packs-describe-screens.md) | A pack describes a screen, and owns the words for its data (proposed) |
| [0029](adr/0029-a-stores-other-purchases-suggest.md) | A store's other purchases suggest its category (proposed) |
| [0030](adr/0030-an-agent-screen.md) | An agent has a screen of its own, and a rule can be taken back (proposed) |
| [0031](adr/0031-a-change-must-beat-chance.md) | A trend is named only when it beats chance (proposed) |
| [0032](adr/0032-where-a-month-could-finish.md) | Where a month could finish is a range from past months (proposed) |
| [0033](adr/0033-two-checks-for-odd-charges.md) | Two checks in code flag odd charges, and a flag is a question (proposed) |
| [0034](adr/0034-leave-one-purchase-out.md) | One purchase can be left out of every total, and each total says so (proposed) |
| [0035](adr/0035-since-you-last-looked.md) | Home says what changed since each member last looked (proposed) |
| [0036](adr/0036-one-approval-for-two-changes.md) | Filing a store and adding its rule is one approval (proposed) |
| [0037](adr/0037-what-if-is-arithmetic.md) | What if is arithmetic on past months, and not advice (proposed) |
| [0038](adr/0038-categories-are-listed-in-sections.md) | A long list of categories is chosen from in sections (proposed) |
| [0039](adr/0039-the-page-asks-the-local-model.md) | The page asks the local model, a few stores at a time (proposed) |
| [0040](adr/0040-show-the-model-how-the-household-files.md) | The model is shown how the household files (proposed) |
| [0041](adr/0041-measure-a-model-from-a-local-server.md) | Another local model can be measured through a server on this computer (proposed) |
| [0042](adr/0042-a-person-says-two-names-are-one-store.md) | A person can say that two names are one store, and take it back (proposed) |
| [0043](adr/0043-the-model-names-the-company-and-code-compares.md) | The model names the company behind a store name, and code finds the matches (proposed) |
| [0044](adr/0044-explaining-a-month-is-subtraction.md) | Explaining a month is subtraction, and says what differed (proposed) |
| [0045](adr/0045-regular-payments-by-rules.md) | Regular payments are found by rules on dates and amounts (proposed) |
| [0046](adr/0046-the-model-says-what-a-payment-is-for.md) | The model says what a regular payment is for, and code finds the overlap (proposed) |
| [0047](adr/0047-one-signature-for-what-was-read.md) | One signature covers what the person settled, and never an unchecked guess (proposed) |
| [0048](adr/0048-a-page-of-sentences.md) | A pack can write a page of sentences, and every number in it opens (proposed) |
| [0049](adr/0049-ask-what-money-in-is.md) | Ask what money in is, and count none of it before the answer (proposed) |
