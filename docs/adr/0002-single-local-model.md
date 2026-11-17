# ADR 0002: One local model, Command R7B 4-bit via MLX

Status: proposed, Nov 1, 2026. **Failed three measurements on Nov 1: free-form SQL 7/20 as first designed, then 6/10 on held-out questions after improving the query interface, then a structured tool at 2/12 and free-form SQL at 4/12 on an independent set (bar 75%). Tool-call format passed every time. Not yet accepted or replaced.** See [the spike results](../spikes/r7b.md).

## Decision

Run exactly one local model, Command R7B quantized to 4 bits, through MLX, loaded once and kept in memory (about 5 GB).

## Why

- **Speed.** Generating each token means reading the whole model from memory, so speed is roughly memory bandwidth divided by model size. A 7B model at 4 bits decodes several times faster than a 32B one on the same Mac. Latency targets (p50 under 10 s) need that.
- **Good enough at SQL and tool use**, if the spike confirms it.
- **One of everything:** one chat template, one parser, one eval matrix. Fewer moving parts for a 40-hour project.
- **Cohere only**, per the PRD.

## Rejected

- **Two local models (small for categorizing, big for asking).** Twice the memory, two templates, two eval matrices.
- **Command R 32B as the default.** Slower decode; kept as a Could experiment with before-and-after numbers.
- **llama.cpp / Ollama.** Would work, but MLX is the native Apple path and the PRD's choice.

## Go / no-go criteria for the spike

Go if, on 20 hand-written spend questions against a small hand-made dataset with the final `ask.*` view shape, run through the production v2-to-template translator with production-sized prompts:

- 18 or more produce a parseable tool call with valid arguments,
- 15 or more produce SQL that runs and matches the gold answer,
- median end-to-end latency under 10 s,
- peak memory under 8 GB for the model process.

Otherwise: try constrained decoding (JSON-schema grammar). If that still fails, revisit the model choice before week 2.

**Measured Nov 1:** tool calls 20/20 (pass), SQL 7/20 (fail), memory 5.54 GB (pass), latency passes only without a second model call (median 13.6 s end to end with one, which fails; 9.5 s to the SQL result with thinking and 6.7 s without). Constrained decoding does not address this failure, because the output is well formed but semantically wrong. The criteria above stay as written. Next: improve the query interface and re-measure on held-out questions before revisiting the model.

**Measured again Nov 1 (#18):** with a reshaped view and tuned prompt, 16/20 on the tuning questions and 6/10 on held-out questions, 60/60 valid tool calls, median about 6.5 s, 5.48 GB. Still a fail on SQL correctness. Next option under consideration: a structured query tool, where the model fills fields and the harness writes the SQL.

**Measured again Nov 1 (#21):** on 12 questions from an independent author, the structured tool got 2/12 and free-form SQL got 4/12, against a bar of 9. Both approaches scored far higher on questions by the prompt's own author. Open question: whether the model or the approach is the limit.

**Measured again Nov 1 (#23, #25):** Command A over the API got 27/30 and 6/12 with SQL, so the model is a real limit, but even it misses the bar on hard questions. Local Command R 32B got 26/30 and 3/12, at 21 to 23 s and 19 GB, failing both PRD limits. So no local alternative beats R7B on independent questions. **Recommendation, pending the owner's decision: accept R7B and change PRD metric 2.**

## Licence

Command R7B weights are published under CC-BY-NC 4.0 plus Cohere's acceptable use policy. Cohere's original repository is gated on Hugging Face, but the review found the `mlx-community` 4-bit copy downloads without a token. The licence terms apply either way, so the prepare step should show them and ask for confirmation rather than rely on the download gate. Confirm exact terms in week 1 and state them in the README. Non-commercial is fine for a public reference project; the README must say others cannot use it commercially.
