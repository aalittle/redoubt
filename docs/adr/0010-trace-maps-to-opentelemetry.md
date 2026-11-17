# ADR 0010: The trace maps onto OpenTelemetry spans, without the OpenTelemetry SDK

Status: proposed, Nov 17, 2026

## Context

The trace (technical-design §9) is a flat log: one JSONL line per decision, ordered by `seq`. It works for the CLI and web inspectors, but it uses field names of our own and has no notion of nesting or duration. Every tool that understands agent traces (Jaeger, Phoenix, Langfuse, Grafana Tempo) expects OpenTelemetry (OTel) instead.

OTel models work as **spans**: timed units of work with a start, an end, a parent, a status, and attributes. Spans form a tree under one `trace_id`. Smaller facts attach to a span as **span events**. OTel's GenAI semantic conventions name the spans and attributes for model calls, tool calls, and agent runs.

Facts this ADR relies on, read on Nov 17, 2026:

- The GenAI conventions moved out of the main semantic conventions repo into [open-telemetry/semantic-conventions-genai](https://github.com/open-telemetry/semantic-conventions-genai). Every GenAI doc there is marked **Status: Development**. The repo has no releases yet, and its schema URL is a TODO. Names can still change.
- `trace_id` is 16 bytes, written as 32 lowercase hex characters. `span_id` is 8 bytes, written as 16. Both must have at least one non-zero byte. Span status is `Unset`, `Ok`, or `Error`, and instrumentation should leave it `Unset` unless there is an error. These parts of the trace API are stable.
- The GenAI conventions do not record message content by default. Prompts, outputs, tool arguments, and tool results are opt-in attributes (`gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`).

`src/redoubt/trace.py` already exists on the open harness-skeleton branch (PR #29), written to the current §9. So this decision changes code that exists but has not merged.

## Decision

**Keep the JSONL event log as the storage format, and add what is needed to map it onto OTel spans without loss.** Do not add the OTel SDK, an exporter, or a collector.

1. **Every event carries `trace_id` and `span_id`.** `trace_id` is stored explicitly. For a run it is the run's UUID as 32 hex characters. An approval trace gets its own random one. `span_id` is 16 random hex characters, and names the span the event opens, closes, or belongs to.
2. **Three event pairs open and close spans.** An opening event also carries `parent_span_id` (null for the root).

   | Opens | Closes | OTel span | Span name | Kind |
   |---|---|---|---|---|
   | `run_start` | `run_end` | `invoke_agent` (root) | `invoke_agent {agent}` | INTERNAL |
   | `model_request` (new) | `model_response` (was `model_call`) | `chat` | `chat {model}` | INTERNAL for local MLX, CLIENT for the API |
   | `tool_call` | `tool_result` | `execute_tool` | `execute_tool {tool}` | INTERNAL |
   | `approval_start` (new) | `approval` | `redoubt.approve` (root of an approval trace) | `redoubt.approve {kind}` | INTERNAL |

   Every other event (`route`, `capability_check`, `injection_check`, `blocked`, `budget`, `memory_read`, `memory_write`, `proposal`, `notice`, `error`) is a span event on the span it happened inside. A capability check and injection check for a tool call sit inside that call's `execute_tool` span. The loop on PR #29 already writes `tool_call` when the model asks for a call, before the check, and closes every call (unknown tool, bad arguments, denied, failed, or run) with a `tool_result`. So this needs no change to the loop's order, and a denied call closes with an error status.
3. **A span that never closes is a crash.** Writing a line when a span opens, not only when it ends, keeps the current guarantee that a crash leaves a useful file. An exporter marks an unclosed span `Error` with `error.type = "unfinished"`.
4. **Closing events carry a status.** `status` is `"unset"` or `"error"`, and an error also sets `error.type` (a short stable code, such as the parser's `reason`). Redoubt never sets `"ok"`, following the OTel guidance above.
5. **Use the GenAI attribute names where one exists.** `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.request.temperature`, `gen_ai.request.seed`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.response.finish_reasons` (only when the provider reports one; PR #29 dropped `finish_reason` because the local path has none), `gen_ai.agent.name`, `gen_ai.tool.name`, `gen_ai.tool.call.id`, `gen_ai.tool.type`, `error.type`. Fields with no OTel equivalent keep their current names in the file. An exporter prefixes them with `redoubt.` (OTel's rule for custom attributes).
6. **Drop fields the timestamps already give.** `latency_ms` on model calls and `duration_ms` on tool results become `end ts - start ts`. `run_end` keeps its totals, because they are what the inspector shows first.
7. **Approvals link back to their run.** An approval trace is its own trace (it happens later, in another process). Its root span is opened by `approval_start`, which carries a `links` entry with the run's `trace_id` and root `span_id`. The `run_id` and `proposal_id` fields stay, so the inspector join does not change.
8. **The schema version goes to `v: 2`.** No v1 traces exist outside test runs, so there is no reader for v1 to keep.

### What stays the same

- The file layout, one writer per run, flush after every line, and `run_end` as the last line.
- Content. The local trace keeps `user_input`, tool arguments (the SQL), `answer`, and `raw_output`, because the inspector exists to show them. This is a deliberate difference from OTel's default. An exporter, when built, drops these by default and needs an opt-in flag to include them, matching OTel.
- Rule 11. Memory text never enters the trace in either form: events carry an entry id and a hash.

## Rejected

- **Stay fully custom.** No new work, but the trace would need a hand-written mapping for any outside tool, and the names would mean nothing to someone who knows OTel. The cost of aligning is lowest now, before PR #29 merges.
- **Use the OTel Python SDK with a file exporter.** Adds dependencies to the harness. The SDK writes a span when it ends, so a crash mid-span leaves nothing, which breaks the trace's main guarantee. It also batches writes by default.
- **Store OTLP JSON directly.** OTLP (OTel's wire format) nests spans inside resource and scope blocks and writes each span once, at the end. That is verbose for the inspectors to read and has the same crash problem.
- **Adopt the GenAI conventions in full,** including `gen_ai.input.messages` for content. They are still in development. Pinning the attribute names we use now, and isolating them in `trace.py`, limits what a rename can break.

## Consequences

- The trace can be exported to any OTel tool by a small converter, built later as its own issue (`redoubt trace export`). It is not part of this change.
- Python field names cannot contain dots, so the pydantic models in `trace.py` give the dotted names as field aliases and write the file by alias.
- When the GenAI conventions change a name we use, the file keeps the old name and the exporter maps it. Note the conventions' commit or release in `trace.py` when this is implemented.
- `gen_ai.provider.name` values for our providers (Cohere API, local MLX) were not checked against the conventions' list of well-known values. Check before implementing.

## Cost

About 2 to 3 hours after PR #29 merges: three new fields per event, two new event types, renamed fields, field aliases, and updated tests. It is implemented as its own issue, not folded into PR #29.
