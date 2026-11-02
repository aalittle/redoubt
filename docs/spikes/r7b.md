# Spike: Command R7B on MLX

Issue #3 (load and render). Issues #4 and #5 add the translator and the go/no-go measurements.

## Model

| | |
|---|---|
| Repo | `mlx-community/c4ai-command-r7b-12-2024-4bit` |
| Revision | `2ae601b3d780410caacd2148c6c96e620144f22d` |
| Size | 4.54 GB download, 4.2 GB on disk |
| Licence | CC-BY-NC-4.0 (non-commercial). Cohere's original repo is gated ("auto") and adds Cohere's acceptable use policy; this MLX copy is not gated. The terms apply either way. |
| Stored at | `~/.redoubt/models/` (outside the repo) |

To download (the prepare script, #14, will do this):

```bash
uv run python -c "from huggingface_hub import snapshot_download; snapshot_download('mlx-community/c4ai-command-r7b-12-2024-4bit', revision='2ae601b3d780410caacd2148c6c96e620144f22d', local_dir='$HOME/.redoubt/models/c4ai-command-r7b-12-2024-4bit')"
```

## How it was run

```bash
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 uv run python spikes/r7b/render.py
```

mlx 0.32.4, mlx-lm 0.32.2, transformers 5.22.1. One user question, one tool (`ask_spending`), temperature 0, max 400 tokens. Loaded from the local path with Hugging Face offline mode on: no network needed.

## Results

Machine: Apple M5, 32 GB.

### Run conditions A: battery, Low Power Mode on, load average about 8.7

| Metric | Run 1 (cold) | Run 2 | Run 3 |
|---|---|---|---|
| Load time | 3.5 s | 2.1 s | 1.7 s |
| Prompt tokens | 1,298 | 1,298 | 1,298 |
| Prompt processing | 238 tok/s | 413 tok/s | 443 tok/s |
| Generated tokens | 124 | 124 | 124 |
| Generation speed | 16.7 tok/s | 15.7 tok/s | 16.5 tok/s |
| Generation wall time | 13.5 s | 11.1 s | 10.6 s |
| MLX peak memory | 5.29 GB | 5.29 GB | 5.29 GB |

### Run conditions B: on power, Low Power Mode off, load average about 3.7

| Metric | Run 1 | Run 2 | Run 3 |
|---|---|---|---|
| Load time | 1.7 s | 1.1 s | 0.9 s |
| Prompt processing | 744 tok/s | 762 tok/s | 780 tok/s |
| Generation speed | 20.3 tok/s | 20.3 tok/s | 20.3 tok/s |
| Generation wall time | 8.1 s | 7.8 s | 7.8 s |
| MLX peak memory | 5.29 GB | 5.29 GB | 5.29 GB |

Output was byte-identical to condition A, as expected at temperature 0.

### What the speed means

**About 20 tokens/s is close to this chip's ceiling, not a setup problem.** Generating each token means reading all the weights from memory once. The base M5's memory bandwidth is roughly 150 GB/s (Apple's published figure as I understand it; not measured here), and the weights are about 4.2 GB, so the theoretical upper bound is about 35 tokens/s. Real decoders reach 50 to 70% of that, and R7B's 256k-token vocabulary makes the output layer unusually large. Power and Low Power Mode cost about 25%; they are not the main limit.

Estimated latency for a two-step spend question at this speed: step 1 is about 8 s (as measured); step 2 adds about 2 to 3 s of prompt processing for the rows plus 3 s for a short answer. **About 14 s, above the PRD's p50 target of 10 s.** Levers to test in #5, biggest first:

1. **Skip the second model call.** "The number" already comes from the SQL result (technical-design §3), so the harness can present the number, SQL, and rows itself, with no second call. One call per question: about 6 to 8 s.
2. **Drop the thinking block** (about 40 of 124 tokens, about 2 s per step), if accuracy holds.
3. **Reuse the prompt cache across steps,** so step 2 only processes the new tokens.
4. **Shorter tool descriptions and a trimmed preamble** to cut the 1,298-token prompt.

The 500-in-5-minutes categorization target is unaffected: the classifier tier (ADR 0006) handles most transactions without the model.

## What the output looked like

The model produced a correct-looking tool call on the first try:

```
<|START_THINKING|>I will use the ask_spending tool to find out how much the user spent on
groceries in Q3 2026. I will then relay this information to the user.<|END_THINKING|>
<|START_ACTION|>[
    {"tool_call_id": "0", "tool_name": "ask_spending", "parameters": {"sql": "SELECT SUM(amount)
    FROM ask.transactions WHERE category = 'Groceries' AND posted_on BETWEEN '2026-07-01' AND
    '2026-09-30';"}}
]<|END_ACTION|>
```

## Observations

1. **The tool-call format matches the template.** A thinking block, then a JSON list inside `<|START_ACTION|>…<|END_ACTION|>`. The control tokens come through as text when decoding, which confirms they are not flagged special (design review finding #11). The parser in #4 can rely on them; the sanitizer must escape them in data.
2. **The SQL has two quiet problems a gold-answer eval would catch.** `SUM(amount)` returns a negative number, because money out is negative; and `category = 'Groceries'` guesses the category's capitalisation. Both argue for listing category names and the sign rule in the tool description, and for scoring by result, not by "SQL ran".
3. **The prompt is already 1,298 tokens with one tool and no data.** Most of it is R7B's built-in tool-use preamble, including a "Default Preamble" telling it to use Markdown. The answer renders as plain text in our UI (technical-design §7a), so our harness instructions should say "plain text, no Markdown".
4. **The thinking block costs about 40 of the 124 generated tokens.** At 16 tok/s that is 2 to 3 seconds per step. Worth measuring with and without it in #5.
5. **Load time is not a problem.** Under 2 s warm on power, under 4 s cold on battery, so NFR 1 (first answer within 60 s of launch) depends on generation speed, not loading.
6. **Process resident memory varied** (2.3 GB on the cold run, 5.2 GB later), because macOS maps the weight file lazily. MLX's own peak (5.29 GB) is the steadier number; use it.

## Round trip through the translator (issue #4)

`spikes/r7b/roundtrip.py` runs Chat v2 → translator → template → R7B → parser → fake tool result (with a quote and newline in a merchant name) → R7B → parser. On power, Low Power Mode off:

| Step | Prompt tokens | Time | Output |
|---|---|---|---|
| 1 | 1,298 | 8.1 s | Thinking block, one valid tool call |
| 2 | 1,513 | 3.3 s | Text answer, no thinking block |

Total 11.4 s for a two-step question, better than the 14 s estimated above, but that was a one-row result and a one-line answer.

**The model's answer was: "You spent a total of -£812.45 on groceries in Q3 2026."** The number is right, but it is negative and it invented a currency. The tool result gave `-812.45` with no currency. This is direct evidence for the design rule that "the number" comes from the SQL result and never from the model's prose, and it adds weight to skipping step 2 entirely (lever 1 above).

## Go / no-go measurement (issue #5)

**Result: NO-GO against ADR 0002's criteria.** Tool-calling is excellent. SQL correctness is far below the bar.

Setup: Apple M5, 32 GB, on power, Low Power Mode off. 396 made-up rows, 20 questions, temperature 0, production-sized prompts (system rules, full schema with category and account names, memory block; median 1,575 tokens). Each gold answer was checked against an independent Python calculation before any model run. Raw results: [r7b-results.json](r7b-results.json). Reproduce with `spikes/r7b/check_gold.py` and `spikes/r7b/measure.py`.

| ADR 0002 criterion | Bar | With thinking | No thinking | Verdict |
|---|---|---|---|---|
| Parseable, valid tool calls | ≥ 18/20 | **20/20** | **20/20** | Pass |
| SQL matches gold (first try) | ≥ 15/20 | **7/20** | **6/20** | **Fail** |
| Median latency | < 10 s | 13.6 s full answer; 9.5 s to the SQL result | **6.7 s** to the SQL result | Pass only without a second model call |
| Peak memory | < 8 GB | 5.54 GB | 5.54 GB | Pass |

p95: 22.8 s for the full answer with thinking; 9.6 s to the SQL result without thinking.

Strict and sign-insensitive scoring gave the same counts, so the sign of the final number was never what decided a result.

### What went wrong (the 13 wrong answers with thinking)

| Cause | Questions | Example |
|---|---|---|
| Sign direction: treats big spending as a high number, despite the rule in the prompt | Q4, Q5, Q9, Q12, Q20 | `ORDER BY total DESC` for "most spent"; `amount > 500` for purchases over $500 |
| Wrong date handling | Q8, Q18 | `posted_on LIKE '2025-12%'` on a date column |
| Grouping by day instead of month | Q11, Q14 | `GROUP BY posted_on` for "each month" |
| Exact merchant match | Q3, Q17 | `description = 'Starbucks'`, when the data says `STARBUCKS #7781` |
| Wrong column | Q7 | `account_kind = 'Income'` |
| NULL handling | Q15 | `COUNT(category) ... WHERE category IS NULL`, always 0 |

The biggest single cause is our own design choice. "Money out is negative" is right for storage, but it makes the natural SQL wrong.

### Other findings

- **Repair does not help.** 3 repairs tried across both configs, 0 fixed. Two repeated a similar mistake. The one-repair rule stays (it is a failure policy), but it should not be counted on for accuracy.
- **Thinking adds cost and no accuracy.** 7/20 with, 6/20 without; about 3 s slower per question. Prefilling `<|START_ACTION|>` skips it cleanly: 20/20 still parsed.
- **Step 2 adds about 3.5 s** and repeats the problem seen in #4: answers like "You spent -2210.53". One of 18 hit the token limit. This supports skipping it.
- **Parallel calls are real.** R7B split Q19 into two calls, and it scored correct. The loop must answer every call in a step.
- **Models emit `\r\n` and a trailing `;`.** Query isolation's subquery wrap (#8) must handle the semicolon and a trailing comment.
- **Usable context is larger than the config suggests.** A fact at the start of a 15,920-token prompt was still found, past the 8,192 in the config. One fact on one test, so treat it as a hint. The practical limit is time: prompt processing drops from about 780 to 505 tok/s, so that prompt took 32 s. Keep prompts to about 2,000 to 3,000 tokens.
- **Speed held at about 20.8 tok/s** generating and about 775 tok/s on prompts, matching #3.

### Plan

The ADR's fallback, constrained decoding, **does not apply**: it fixes malformed output, and the format is already 20/20. The problem is meaning. Before replacing the model, test whether a better interface fixes it, because most failures look fixable: give the view a positive `spend` column so "most spent" and "over $500" read naturally, add month and date helpers or short worked examples, list real merchant strings, and tell the model to use `ILIKE`. Re-measure with **new held-out questions as well as these 20**, since prompt rules tuned on the same 20 would flatter the score. If that still misses 15/20 on the held-out set, the next options are parameterized query tools in place of free-form SQL, then a different Cohere model. Tracked in a follow-up issue.

## Limits of this measurement

- 20 questions is small, and one person wrote the questions, the data, and the prompt.
- Temperature 0 gives one sample per question. Latency is one run per question.
- The dataset is simple. Real bank data is noisier, so expect accuracy to be lower, not higher.

