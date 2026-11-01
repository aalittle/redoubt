# ADR 0002: One local model, Command R7B 4-bit via MLX

Status: proposed, Nov 1, 2026. Becomes accepted or replaced by the week 1 spike.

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

## Licence

Command R7B weights are published under CC-BY-NC 4.0 plus Cohere's acceptable use policy. Cohere's original repository is gated on Hugging Face, but the review found the `mlx-community` 4-bit copy downloads without a token. The licence terms apply either way, so the prepare step should show them and ask for confirmation rather than rely on the download gate. Confirm exact terms in week 1 and state them in the README. Non-commercial is fine for a public reference project; the README must say others cannot use it commercially.
