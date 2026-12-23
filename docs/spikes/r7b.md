# Spike: Command R7B on MLX

Issue #3 (load and render). Issues #4, #5, #18, #21, #23, #25, #26 and #57 add the translator and the go/no-go measurements.

## Model

| | |
|---|---|
| Repo | `mlx-community/c4ai-command-r7b-12-2024-4bit` |
| Revision | `2ae601b3d780410caacd2148c6c96e620144f22d` |
| Size | 4.54 GB download, 4.2 GB on disk |
| Licence | CC-BY-NC-4.0 (non-commercial). Cohere's original repo is gated ("auto") and adds Cohere's acceptable use policy; this MLX copy is not gated. The terms apply either way. |
| Stored at | `~/.redoubt/models/` (outside the repo) |

To download, run `scripts/prepare.sh`. What it runs is the same as:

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

## Second measurement: better query interface (issue #18)

**Result: still NO-GO. 6/10 on held-out questions against a bar of 8/10.**

The held-out questions and their gold answers were committed before any tuning, and the prompt was frozen in a commit before the one final run (see git history). The bar stayed at 75%.

| Config | Original 20 (tuned on) | Held-out 10 (never tuned on) | Median to SQL result |
|---|---|---|---|
| No thinking | **16/20** | **6/10** | 6.9 s (original), 6.2 s (held-out) |
| With thinking | 15/20 | 4/10 | 9.1 s |

All 60 replies parsed as valid tool calls. Peak memory 5.48 GB. Results: [r7b-results-2.json](r7b-results-2.json). Scoring ignores sign here, because `spend` is positive by design; that rule dates from #5, where it made no difference.

What changed from #5: the view gained `spend` (positive for purchases, negative for refunds, 0 for transfers and income), `year`, `month`, and `quarter`, and the prompt gained rules and worked examples. Tuning took three passes on the original 20: 9, 13, then 16.

### What the gap means

**80% on questions the prompt was fitted to, 60% on new ones.** The interface did help, since first-try SQL now always runs in the no-thinking config, and sign mistakes and date errors mostly disappeared. But part of the 16/20 is overfitting. 10 questions is a small sample, so 6/10 is a rough estimate, not a precise one. It is well below the PRD's metric 2 as well, which asks for 90% (27/30).

### The held-out misses (no thinking)

| Question | What it did | Fair miss? |
|---|---|---|
| Q103 Top merchant, not counting rent | Copied the rule's placeholder: `ILIKE '%name%'`, returning no rows | Yes |
| Q108 NS Power bill | `category ILIKE 'NS Power'`, though the rules say merchants are not categories | Yes |
| Q110 Paid toward Visa from chequing | `category = 'Visa'` | Yes, though it is a hard question |
| Q106 Spending per category | Correct totals, plus Income and Transfer rows showing 0, so the row count differs from gold | **Arguably not.** Counting it gives 7/10, still below the bar |

### Other findings

- **Wrong answers look right.** Every miss ran and returned a clean number. Nothing flags it, except a person reading the SQL. For a finance tool this is the most serious problem.
- **Memory text leaks into queries.** "'Trader J' means Trader Joe's" produced `description ILIKE '%Trader J%'` on an unrelated question (Q4), even with a note saying to ignore unrelated notes. An earlier note, "Asks about Q3 often", produced a made-up date filter. Injecting memory into the prompt has a real accuracy cost, so it should be selective.
- **Thinking is worse here,** as well as slower. Drop it.
- **Null sort order is a trap.** A null `spend` broke "most spent", because Postgres sorts nulls first under `DESC`. The view uses 0.
- **Tool calling stays reliable.** Valid tool calls are now 60/60 across this run, on top of 40/40 in #5. The model is good at filling in structured calls and weak at writing correct SQL.

### Options

1. **Structured query tool (tested in #21; did not help).** The model fills in fields such as category, merchant, account, period, measure, and grouping, and the harness writes the SQL. This plays to what the measurements show the model does well, and it removes whole classes of wrong SQL. The SQL is still shown, and still runs under query isolation. It changes a PRD decision ("the agent generates SQL only") and needs its own measurement on new held-out questions.
2. **A larger local Cohere model** (Command R 08-2024, 32B). It may write better SQL. It would run several times slower, at a rough estimate 5 tok/s, so a query would take 20 s or more and break the latency target. Untested.
3. **Accept lower accuracy** and change PRD metric 2. Not recommended: confident wrong numbers are the product's core risk.

Any retry needs **new** held-out questions. These 10 have now been seen.

The technical design is unchanged until an option is chosen.

## Third measurement: structured query tool (issue #21)

**Result: NO-GO, and the tool did not beat free-form SQL.** The hypothesis behind the option recommended above was not supported.

The 12 new questions came from a **separate agent that had not seen the tool design**, and were committed unread before the tool existed. The tool was then tuned on the 30 known questions only, frozen, and run once on the new set. The bar was 75% correct, with a decline not counting as correct.

| Approach | 30 known questions (tuned on) | 12 independent questions | Declined | Wrong |
|---|---|---|---|---|
| Structured tool | 25/30 | **2/12** | 1 | 9 |
| Free-form SQL (frozen #18 prompt, never tuned on these) | 22/30 | **4/12** | 0 | 8 |

Bar for the 12: at least 9. Results: [r7b-results-3.json](r7b-results-3.json), [r7b-results-3-sql-baseline.json](r7b-results-3-sql-baseline.json). The 22/30 for free-form SQL combines 16/20 and 6/10 from #18. All replies were valid tool calls. Median about 7 s, 5.56 GB peak.

### What it means

1. **My own question sets flattered every approach.** The same prompts scored 73 to 83% on questions by the prompt's author and 17 to 33% on an independent set. This is the most important finding of all three measurements, and it means #5 and #18 overstate real accuracy too. The independent set is harder than my sets: about half combine several conditions. Real use may fall between them, but nothing here shows it reaches the bar.
2. **The tool's coverage is too narrow.** 6 of the 12 can't be expressed in its fields at all: two merchants together, income minus spending, months over a threshold, a difference between months, an average across months, and day of week. So a perfect model would stop at 6/12, below the bar.
3. **The model rarely declines.** On those 6, it declined once and returned a confident wrong number 5 times, including 64,000 for a net savings question. A decline option does not produce declines by itself.
4. **On the 6 questions the tool can express, it got 2.** Examples: using the Utilities category for "NS Power bills", and passing `measure: list` with `group_by` on a ranking question. A charitable reading adds Q202, which gave the right monthly counts of 3, 3, and 3 when asked for the total of 9.
5. **Free-form SQL fails differently.** Its queries are expressive but often contradictory: `month = '2026-09' AND month = '2026-08'`, or a `month` compared with a full date. All 12 ran, and 8 returned wrong numbers.

### Where this leaves ADR 0002

Reliable at: tool-call format (154/154 valid across all runs), speed, memory. Not reliable at: turning a varied question into a correct query, in either form, on evidence from one independent set of 12.

What we still don't know is whether **the model** is the limit or the approach is. A stronger Cohere model on the same frozen prompt and the same 12 questions would answer that. Command A over the API is allowed for synthetic data, and this data is made up, so that is the cheapest test. It needs an API key.

Whichever way that goes, the harness work is unaffected: messages, tools, the loop, trace, capabilities, and approvals don't depend on this choice, and the model sits behind the provider interface.

## Fourth measurement: Command A on the same prompts (issue #23)

**Is the model or the approach the limit? Both, in different ways.**

Same frozen prompts, questions, and scoring, on `command-a-03-2025` over the Cohere API. Only fictional questions, schema, and notes left the machine, and SQL ran locally. Results: [command-a-baseline.json](command-a-baseline.json).

| | 30 known questions, SQL | 12 independent, SQL | 12 independent, tool |
|---|---|---|---|
| Command R7B, local | 22/30 | 4/12 | 2/12 |
| Command A, API | **27/30** | **6/12** | 2/12 |

Median API call 3.4 s, against about 6.5 s locally.

### What it means

1. **The stronger model is clearly better at SQL on ordinary questions:** 90% against 73%. R7B is a real limit.
2. **The structured tool is the limit on its own.** Both models got 2/12, so a stronger model doesn't rescue it. **Drop it.**
3. **Hard questions are hard even for Command A.** 6/12 is below the bar of 9. Two misses look unfair on reading: Q212 found the right day but returned 4, not Thursday, and Q204 returned both totals, not the winner's name. Counting them gives 8/12, still below 9. The scoring was not changed.
4. **Its misses are subtler, and so more dangerous to spot.** Q211 was off by 0.2%, because `category != 'Rent'` silently dropped rows with a null category. That's a read-surface lesson: a view could return a non-null category such as `Uncategorized`.

Command A can't serve real data under the PRD. So real local accuracy is R7B's unless a local model does better. Command R 32B is untested. It would be in the same family with slower speed, and the PRD already lists it as a Could.

### Recommendation

1. **Keep R7B and free-form SQL through the reshaped view** (#18), and drop the structured tool.
2. **Publish the honest numbers,** side by side with Command A, on an independent question set. This serves the project's stated point: the harness is the product. "The router lets you opt in to a stronger model on synthetic data, and here is exactly what that buys" is a stronger demonstration than a flattering score.
3. **Change PRD metric 2.** 27/30 isn't reachable by R7B on independent questions. It could become a published number with a floor, tested on questions the prompt's author did not write.
4. **Make wrong answers easier to catch:** always show the SQL and the rows, as the PRD already says, and say plainly in the UI and README that answers can be wrong.

These change a PRD decision, so they are the owner's call.

## Local Command R 32B (issue #25)

**Result: don't switch. Stay with R7B.** It meets neither half of the decision rule, which was set before the run: it had to clearly beat R7B's accuracy, and have a realistic path to the PRD's limits.

`mlx-community/c4ai-command-r-08-2024-4bit` (18.18 GB) on the frozen free-form SQL rules and examples, rendered with its own template. Results: [command-r-32b.json](command-r-32b.json).

| | 30 known | 12 independent | Median time | Peak memory | Generation |
|---|---|---|---|---|---|
| Command R7B, local | 22/30 | **4/12** | about 6.5 s | 5.5 GB | about 20.8 tok/s |
| **Command R 32B, local** | 26/30 | **3/12** | **21 to 23 s** | **19.0 GB** | about 5.7 tok/s |
| Command A, API | 27/30 | 6/12 | 3.4 s | n/a | n/a |

PRD limits: p50 under 10 s, peak under 16 GB. All 42 replies were valid tool calls.

- **Accuracy:** better on the known questions, and no better on the independent set. 3 versus 4 of 12 is within noise, so "no clear gain" is the fair reading.
- **Speed and memory:** it fails both limits, with no path to either. The weights alone are about 17 GB, and the only cuts available are lower quality.
- **This run was on battery** (Low Power Mode off), unlike the R7B and Command A runs. Battery cost R7B about 25%, partly with Low Power Mode on, so 32B on power might reach about 17 s. That still fails, and accuracy isn't affected, so a rerun wouldn't change the decision.
- **Prompts aren't identical.** This template has a shorter built-in preamble (about 1,215 tokens against 2,110) and no prefilled action.
- **The memory leak showed up again:** Q1 applied the note "prefers amounts without cents" as `ROUND(SUM(spend), 0)`, which made its total wrong. A note about display changed a calculation. This supports adding memory to the prompt selectively.

### Recommendation after #25

Keep Command R7B. Keep free-form SQL through the reshaped view. Drop the structured tool. Publish side-by-side numbers on independent questions. Change PRD metric 2. These are the owner's calls. See the recommendation under the fourth measurement, and `docs/prd-questions.md` #24.
## Fifth measurement: simpler views and an SQL checker (issue #26)

**Result: no-go.** On 36 new questions, the new setup gave 12 confident wrong answers against the baseline's 14. The bar needed them halved. Two of the 12 are a scoring artifact (below); counting them as correct gives 10, which still fails.

**What changed.** Two fixes that add no model calls on the normal path:
- **Views that do the hard steps** (`money.transactions`, `money.monthly_spend`): a cleaned `merchant` column, `income`, `weekday`, `Uncategorized` in place of null categories, and a zero-filled row for every month and spending category. They live in their own schema, so the frozen #18 view and every gold answer are unchanged.
- **A checker** (`spikes/r7b/sql_checker.py`, sqlglot 30.41.0) that reads the SQL before it runs. It flags an `ILIKE` with no `%` on merchant text, a badly formatted `month` or `quarter`, one column required to equal two values, two columns with the same name, and the same expression computed twice. On a flag, the model gets the checker's message for its one repair. If the repair is flagged too, it declines.

**How it was run.**
- An agent that had not seen the views, checker or prompt wrote 36 questions and tagged each `everyday` or `hard` before any run. Every gold answer matched an independent Python calculation. The questions were committed (9e37368) before the setup existed.
- The setup was tuned only on the 42 questions already seen, then frozen (5dbb0ee) before one final run.
- Both setups use the same runner as #18: R7B 4-bit, greedy decoding, no thinking, one repair. Results: `r7b-results-4-views-checker.json`.
- Scoring ignores the sign, as before, except Q327, whose right answer is negative.

| 36 new questions | Correct | Declined | Wrong but confident |
|---|---|---|---|
| Baseline (frozen #18) | 21 | 1 | 14 |
| New views and checker | 20 | 4 | 12 |
| Baseline, everyday (17) | 13 | 0 | 4 |
| New, everyday (17) | 13 | 0 | 4 |
| Baseline, hard (19) | 8 | 1 | 10 |
| New, hard (19) | 7 | 4 | 8 |

**Against the bar** (confirmed on #26 before the run):

| Condition | Needed | Result | Met |
|---|---|---|---|
| Wrong but confident at least halves | 7 or fewer | 12 | No |
| Wrong but confident at most 1 in 4 | 9 or fewer | 12 | No |
| Correct does not fall | 21 or more | 20 | No |
| Checker flags at most 1 in 10 correct R7B queries, and 1 in 10 gold | 2 and 7 | 0 of 20, 0 of 78 | Yes |

**The checker.**
- It raised no false alarms: none of R7B's 20 correct first queries, and none of the 78 gold queries.
- It caught no runnable wrong answer: of the 12 first queries that ran and returned wrong rows, it flagged 0. Its one flag (Q324, the same sum computed twice) was on a query Postgres would have rejected anyway, and the repair did not fix it. In tuning it caught 1 of 19. The hand estimate in #26, 6 of 8, was far too high: R7B's wrong queries on these questions are mostly sensible SQL that answers a different question, which is what the issue warned a checker cannot see.
- So the 3 extra declines came from SQL errors on the new views that the one repair did not fix, not from the checker.

**The views.** 3 questions went from wrong to correct (Q305, Q328, Q336), and 4 from correct to wrong (Q316, Q330, Q331, Q333). Two of the 4 are a scoring artifact, found by the review: on Q330 and Q331 the new setup returned the right stores with the right amounts, but named by the cleaned `merchant` ('LOBLAWS') while gold uses the bank text ('LOBLAWS 1023'), and scoring compares text exactly. Scored by hand as correct, the new setup has 22 correct, 4 declined, 10 wrong: correct no longer falls, but wrong is still above both limits (7 and 9), so the verdict holds. The published numbers stay as scored, because the scoring was fixed before the run. The artifact is still a real cost of the views: a cleaned name is not what the bank statement shows. On everyday questions the two setups tie. The hard questions are where both fail.

**What it means.** Neither fix reduces confident wrong answers enough to matter. The baseline here (21/36, 58%) is higher than on the #21 set (4/12), so this set may be easier, but the comparison between setups is on the same questions and holds. The next levers are the ones #26 left out: examples matched to each question, or asking twice and declining when the answers differ. Each would need its own issue. Changing PRD metric 2 remains the owner's call.

**Limits.**
- 36 questions, one sample each at temperature 0. A difference of one or two answers is noise.
- The question author was a separate agent, but the same model family wrote the setup.
- Tuning was two passes on the 42 known questions. More tuning might move the numbers, but on questions already seen.
- Scoring compares result rows, not SQL, so an answer can count as correct by luck. The baseline's Q331 query applies its year filter to only one category because AND binds before OR, yet its rows match gold.
- The order of the commits (questions 9e37368, freeze 5dbb0ee, results 838b094) is the only record that the held-out set ran once, after the freeze.

## Sixth measurement: read the question in code, then a template or R7B (issue #57)

**Result: no-go.** On 40 new blind questions, the new setup gave 19 confident wrong answers against the baseline's 16, and 20 correct against 22. It fails every condition of the bar.

**What changed.** Reading the question was split from writing the SQL:
- **Code reads the question** (`spikes/r7b/reading.py`): merchant, category and account names are matched against the real values in the data; period words become exact months; "posted only" and left-out categories are noted. The pack supplies the vocabulary (`pack_vocab.py`). What the reader cannot read is reported, not guessed.
- **The kind of answer** (total, count, average per item or per month, biggest item, top N, one total per month or per group, comparison) comes from word rules, and from R7B choosing from a fixed list when no rule fires (`route57.py`).
- **Routing.** When the whole reading resolved and the kind is common, code fills a fixed SQL template and no model writes SQL. Otherwise R7B writes it, with the reading given as hints, and a meaning check compares its SQL with the reading before it runs.

**How it was run.**
- A separate agent wrote 40 questions in natural wording, tagged before any run, with gold checked against an independent Python calculation. They were committed (ffc8342) before the reader existed.
- The setup was tuned on the 42 known questions only (24, then 32, then 32 correct), then frozen (d2ca458) before one final run. Results: `r7b-results-5-reading.json`.
- Scoring as in #26, written into the issue and `measure57.py` before the run, plus one change: text compares with a trailing token containing a digit, and a trailing ' REFUND', removed, so 'LOBLAWS' matches 'LOBLAWS 1023'. The issue named only the store number; the ' REFUND' part was in the frozen code but not written down. It also merges names that differ only that way ('SOBEYS #412 REFUND' and 'SOBEYS'). The review re-scored every answer with the plain #26 rule: no outcome changes in either setup.

| 40 new questions | Correct | Declined | Wrong but confident |
|---|---|---|---|
| Baseline (frozen #18) | 22 | 2 | 16 |
| Code reading, templates, R7B | 20 | 1 | 19 |
| Baseline, everyday (19) | 14 | 0 | 5 |
| New, everyday (19) | 14 | 0 | 5 |
| Baseline, hard (21) | 8 | 2 | 11 |
| New, hard (21) | 6 | 1 | 14 |

**Against the bar** (confirmed on #57 before any work):

| Condition | Needed | Result | Met |
|---|---|---|---|
| Wrong but confident at most 1 in 6 | 6 or fewer | 19 | No |
| Correct rises by at least 4 | 26 or more | 20 | No |
| Template answers correct at least 9 in 10 | 18 of 20 | 14 of 20 | No |
| Meaning check flags at most 1 in 10 correct R7B queries | 0 of 7 | 1 of 7 | No |

**Which part of the reading failed.** A separate agent wrote the expected reading of each question from the question, its gold SQL and the data, without seeing the reader (`holdout4_readings.py`; scored by `reading_accuracy.py`):

Counted only on the questions where each part appears, plus false readings where it doesn't:

| Part | Right where present | Read where absent |
|---|---|---|
| Merchants | 12 of 12 | 0 |
| Months | 35 of 35 | 0 |
| Categories | 19 of 20 | 2 (Q429 Rent, Q432 Travel) |
| Left-out categories | 1 of 2 | 0 |
| Posted or pending | 1 of 5 | 1 (Q418 read as pending only) |
| Kind of answer | 26 of 40 (word rules 21 of 26; R7B 5 of 14) | |
| Whole reading | 22 of 40 | |

Merchant and period lookups held up on wording they had never seen. The failures are in judging what kind of answer is wanted, and in qualifiers: 4 of the 5 "posted only" questions were missed, all phrased differently from the known set.
- **R7B as a labeller got 5 of 14, and the number partly measures format.** In 5 of the 14 it answered in prose rather than a label. Of the 5 counted right, one is a label word found inside prose, and two are the "other" fallback matching an expected "other" (one was a refusal). It gave a clean, correct label 2 times in 9. Where it did label, it leaned on "average per month" for plain totals ("What did gas cost us over the summer?", "What did Spotify cost us last year?").
- **The word rules overfit the 42 known questions.** "Count the pending ones too" read as a count; "average monthly bill" as an average per bill; "Costco trip" as the Travel category; "posted charges only" and "only stuff that's posted" were missed; "leaving rent out" was not seen as leaving rent out.
- **The meaning check caught almost nothing**, as the #26 checker did: it flagged 2 first queries, one of them correct.

**Where the loss came from.** Not the templates. On the 20 questions sent to a template, the baseline and the new setup both got 14 right and 6 wrong (the new setup fixed Q404, Q411 and Q417 and broke Q406, Q412 and Q432). The whole loss is on the 20 questions sent to R7B: baseline 8 correct, 10 wrong, 2 declined; new 6 correct, 13 wrong, 1 declined. Some of that is wrong hints: Q401's hint said "count" for "count the pending ones too", and Q418's said "pending only". But on Q408 and Q423 the reading was right and R7B still did worse with it than without it. The everyday tie (14 / 0 / 5 each) hides four swaps each way.

**What it means.**
- Tuning lifted the known questions from 24 to 32 correct and did not carry over to new wording. Rules and prompts written against a small question set keep failing this way: #26 and #57 both did.
- The merchant and period lookups are worth keeping: they were right on every blind question that had them, and they can be shown to the person.
- Judging the kind of answer is the weak link, and it is a classification task. A general-purpose classifier built for that is the obvious next thing to test, measured on this labelled set (40 questions with expected readings) against word rules and R7B. It needs a PRD change ("Cohere models only") and its own ADR.
- Templates did no harm here and no good: equal to the baseline on the questions they took. They are only as good as the reading that picks them, which was wrong on 18 of 40 questions.
- Passing the reading to R7B as hints made it worse on this set. A wrong hint is followed, and even right hints did not help.
- This meaning check was weak by construction: it passes when the left-out category's name appears anywhere, including `category = 'Rent'`. It caught almost nothing, but that says little about meaning checks in general.

**Limits.**
- 40 questions, one sample each at temperature 0. One or two answers of difference is noise; three conditions missed by wide margins are not.
- The expected readings were written by one agent; several (Q425, Q434, Q436) involve judgement, listed in its notes.
- I saw parts of the held-out questions in the question author's report before freezing (a few question numbers and topics, no wording or answers). The frozen setup does not use them.
- Git shows the questions were committed before the reader was committed, and the freeze before the results. It cannot show that the reader was written after the questions (it was, in this session), or that the held-out run happened once.
- The meaning check's condition rests on one flag out of 7.
- Two tests were added after the freeze (the GROUP BY rule, and kind rules that must stay silent). Tests do not change behaviour.

## Seventh measurement: a local classifier for reading the question (issue #59)

**Result: no-go for both arms.** Both read the kind of answer worse than always answering "total". Laya came close on qualifiers but made false readings; R7B read a qualifier into almost every question. Neither meets the bar.

**Why this was tested.** #57 showed that code looks up names and months reliably, but that two parts of reading a question failed: the kind of answer wanted (total, count, average per month, top few, and so on), and qualifiers such as "posted charges only" or "leaving rent out". Both are classification tasks, so a model built for choosing between options might do them better.

**The two arms** (`spikes/r7b/laya59.py`):
- **Laya**, typed-decisions checkpoint (Convai Innovations, Apache 2.0, 421M-parameter ModernBERT encoder; revision `ed6524f5`). Runs locally on CPU. One "choice" question picks the kind of answer from the 13 options; one "noul" question per qualifier gives the probability it is present. Its loading code was read before it ran, and runs with Hugging Face offline.
- **R7B, scoring options.** Instead of letting R7B write a reply, each option is scored by how likely R7B is to give it as its whole reply, and the likeliest wins. That removes the format problem from #57, where R7B often answered in prose. The yes/no qualifier questions use contextual calibration (the model's lean towards "yes" on an empty question is subtracted), which cut false readings on the known questions from 47 to 14.

**How it was run.**
- Both arms use the same 13 options with the #57 descriptions. R7B's kind prompt is the one #57 sent to it (after the fix below).
- Tuning used only the 42 known questions. A longer set of descriptions scored worse for Laya (24 of 42 against 27) and was dropped; nothing else was changed.
- The setup was frozen and committed (615ee24) before either model saw the 40 held-out questions. Laya ran once. R7B ran twice: see "The R7B prompt bug" below.
- The issue also listed a "pending included" qualifier. It has no field in the expected readings, so it was not asked; reading it as "pending only" counts as a false reading, as the bar comment says.
- The tuning numbers in this section come from the run logs; tune mode saves no results file.
- Scored against the expected readings written blind for #57 (`holdout4_readings.py`). A qualifier counts as read when its probability is above 0.5. The bar's "8 qualifiers" turned out to be 7 in the expected readings (5 posted or pending, 2 left-out categories); it was applied as 6 of 7, recorded on the issue before the run.
- Results: `r7b-results-6-laya-laya.json`, `r7b-results-6-laya-r7b.json`.

| 40 held-out questions | Kind of answer right | Qualifiers caught (of 7) | False qualifier readings | Seconds per question |
|---|---|---|---|---|
| Bar | 32 or more | 6 or more | 1 or fewer | |
| Always answer "total" (22 of the 40 are totals) | 22 | | | |
| #57: word rules, R7B reply when no rule fires | 26 | 2 | 1 | |
| Laya | 17 | 6 | 5 | 0.4 |
| R7B scoring options | 18 | 7 | 45 | 19 |

**Confidence.** Each arm's answers were split at its own median confidence (the split was in the frozen code):

| | Kind right, more confident half | Kind right, less confident half |
|---|---|---|
| Laya | 13 of 20 | 4 of 20 |
| R7B scoring options | 13 of 20 | 5 of 20 |

**What went wrong.**
- **Laya reads any period as "one total per period".** Of its 23 misses, 9 are plain totals with a period ("last month", "over the summer", "last year") labelled `per_period`, 5 of them with confidence above 0.8. It was also very sensitive to wording: a few words added to each description moved it 3 questions on the known set.
- **Laya's qualifiers are close but not clean.** It caught 6 of 7 but made 5 false readings: 3 "posted only" on questions that never say it, and 2 "pending only" on questions that say pending charges are included. Its probabilities barely separate the cases: its one left-out catch (Q430) was at 0.52, and a false "posted only" scored 0.66, level with true ones at 0.59 to 0.69.
- **R7B leans on "average per month"** (14 of its 40 picks), the same lean it showed as a labeller in #57. Its qualifier answers are unusable: even after calibration it made 45 false readings across 33 of the 40 questions, so its 7 of 7 catches mean nothing.

**What it means.**
- A general decision model is not enough on its own. Laya, zero-shot, did worse than always answering "total" on this task. Fine-tuning it on our own questions is the obvious next step for Laya, but we have 82 labelled questions, and whether that is enough is untested.
- R7B does not know which kind of answer is wanted; #57's low score was not only a format problem. Forced to pick from the options, it did worse (18) than when it wrote a reply and word rules covered most questions (26).
- Qualifiers remain unsolved by every method tried. The plain option is to show the reading to the person ("posted charges only: no") and let them correct it.

**Limits.**
- 40 questions, one run each. The confidence result rests on 20 questions per half.
- I had seen these 40 questions and every #57 miss. The setup was frozen on the 42 known questions first, but these 40 are weaker evidence than a fresh set.
- The expected readings come from one agent; three are judgement calls (Q425, Q434, Q436).
- Laya ran on CPU in float32; its authors trained it in bfloat16 on GPU. Results on GPU could differ slightly.
- R7B option scoring sums log-probabilities over each option's tokens. Four options are 2 tokens and the rest 4, but the extra tokens are near-certain, so length explains little.
- Calibration used a single content-free input ("N/A"); the method's authors average several.

**The R7B prompt bug.** The fresh reviewer found that the first R7B run used the wrong prompt: the default chat template instead of #57's, the reply opener `<|START_RESPONSE|>` twice, and no beginning-of-text token. That run scored 26 on the kind of answer, 20 false qualifier readings, and was right 19 times in 20 in its more confident half. Most of that was the majority class: it answered "total" 28 times, and 22 of the 40 questions are totals. The prompt was rebuilt to match #57 exactly, with a test that compares it with what #57 sent (ff2f12d), checked on the 42 known questions (16 of 42; nothing was changed in response), and the held-out set run a second time. Only the corrected run is reported above. The first is kept as `r7b-results-6-laya-r7b-bad-prompt.json`. Running the held-out set twice is a departure from the method; the fix was mechanical and did not use the first run's results, and the second run scored lower.

## Limits of this measurement

- 20 questions is small, and one person wrote the questions, the data, and the prompt.
- Temperature 0 gives one sample per question. Latency is one run per question.
- The dataset is simple. Real bank data is noisier, so expect accuracy to be lower, not higher.

