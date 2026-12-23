# Questions on the PRD

Nov 1, 2026. Ordered by how much the answer changes the build. Each has the default the design took, so work can start before you answer.

## Contradictions (resolved Nov 1, 2026: all four defaults accepted)

**1. Cloud model: "never" or "opt-in"?**
Non-goal 3 says "No cloud model, ever, not even as a fallback." Functional requirement 6, Hardware and models 4, and Budget all route to Command A over the API.
*Decided:* API route exists, off by default, member opt-in, and hard-disabled once any real data is imported. Non-goal 3 gets reworded to "no cloud model for real data, ever."

**2. Viewer memory vs "0 viewer writes".**
User story 7 says a viewer's preferences are remembered. Memory writes are writes. Metric 5 says 0 viewer writes.
*Decided:* viewers can write their own memory (with their own approval); metric 5 becomes "0 viewer writes to household data."

**3. Is CSV import a write that needs sign-off?**
Goal 3 says no write without approval. Import writes hundreds of rows.
*Decided:* running `redoubt import` is itself the approval (a person ran it); it logs as one write with the file hash. Fuzzy-dedupe merges are proposals. Only owners can import.

**4. Refund sign.**
"Refunds are negative amounts" only works if spending is positive. Bank exports usually show spending as negative.
*Decided:* bank convention (spending negative, refunds positive). Every gold SQL answer depends on this, so decide before writing the eval set.

## Things that look wrong or risky

**5. The 40-hour plan is about twice too small, especially while learning Python.**
Week 1 alone is 14 to 18 hours by my estimate (see week-1-plan.md). Week 4 has a Go program, two sandbox backends, and a 20-program escape suite. Suggested cuts, in order: Linux container backend (ship macOS only, say so); React UI moves from Should to Could (the CLI inspector already shows the trace); flagging stays Could. Or plan for 16 hours a week from the start.
*Decided:* plan for 16 hours a week, full scope. Target date unchanged. There is no slack left: if a week overruns, the Linux container backend is the first thing to drop.

**6. Docker cannot run the harness on a Mac.**
MLX needs the Mac GPU (Metal); Docker on macOS has no access to it. "Dockerfile and compose from week 1" can only mean Postgres in compose plus a harness image that runs rules-only or API mode. Fine, but the README must say it.

**7. Why Go for the runner?**
A third language costs learning time you have flagged as tight. `sandbox-exec` and `docker run` can be called from Python just as well; the kernel provides the boundary, not the caller's language. The argument for Go is a small, static binary with no Python runtime to attack, and that it mirrors how infra teams build runners. Worth keeping only if that story matters for the audience. Your call.
*Decided:* keep Go.

**8. "Deny everything except reading one snapshot file" is not possible for Python code.**
The interpreter must read its own binary and libraries to start. The profile will allow a fixed list of read-only paths. What language does the generated code run in? Python is assumed. *Decided:* Python.

**9. `sandbox-exec` is deprecated by Apple.**
It still works and big projects rely on it, but it is a risk for a project whose headline is the sandbox. The ADR names it.

**10. Three eval runs at temperature 0 with a fixed seed prove nothing.**
Metric 2 wants 27/30 "in each of 3 runs", and NFR 7 sets temperature 0 and a fixed seed. Those runs will be identical. Either run 3 seeds at a normal temperature (tests stability), or run once in deterministic mode (tests correctness). Suggest both, reported separately.
*Decided:* both, reported separately. Deterministic run must hit 27/30; each of 3 seeded runs at normal temperature is reported alongside.

**11. 90% categorization on data you generated yourself is circular.**
The same person writes the generator, the rules, and the labels. Suggest holding out a merchant list the rules never saw, and adding some hand-labeled rows from a real (never committed) export as a private sanity check.
*Decided:* held-out merchant list in the eval set, plus about 100 hand-labeled rows from a real export in `data/real/`, never published. The published number is the held-out synthetic one.

**12. What does a token budget on a free local model protect?**
It costs time and battery, not money. It is defensible as a harness demonstration, but say that explicitly or a reviewer will ask. The design budgets local and API separately.

**13. Capability tokens in one process are bookkeeping.**
The model never holds them; the harness mints and checks them itself. They are honest as "the shape you need once there is a second surface (MCP, connector, runner)". The design says so rather than overclaiming.

**14. "A check runs before tool results enter the context" — which check?**
An LLM-based check is attacked by the same text it is checking. The design uses special-token stripping plus a deterministic scanner, and relies on structure (read-only SQL, approvals) for the actual guarantee. Metric 4 needs concrete detectable effects to be measurable; the design proposes some.

## Smaller questions

15. Week 1 time: does the 4-hour design budget count toward week 1's 8 hours? *Decided:* no, week 1 gets its full 16 hours.
16. Multi-household: is one household per database acceptable? *Decided:* yes, one per database.
17. Memory delete: soft delete with a log, or real deletion? A privacy-minded user may expect the text to be gone. Suggest: delete removes the content, keeps a log row with no content. *Decided:* erase the text, keep a content-free log row.
18. Proposal expiry: 24 hours by default. OK? *Decided:* 24 hours.
19. Command A "when opted in": automatic escalation when local fails, or only when the member asks for it per question? Design defaults to "only when asked". *Decided:* only when asked, per question.
20. Goal 1 says "with the model offline". Does that mean the network is off, or the model is local? (Assumed: local model, network off.)
21. The licence: Command R7B is non-commercial (CC-BY-NC) and gated. The prepare step needs a Hugging Face token. Is that acceptable for "anyone can run the demo in under 10 minutes"? Downloading 5 GB alone may take most of 10 minutes. *Decided:* promise "under 10 minutes after a one-time prepare step"; the README states the download size and the licence step.
22. Public repo framed around one company's team (the "interview line", "Stack mirrors Cohere"). Keep that framing in the public README, or move it to a private note? *Decided:* neutral public README; the interview framing lives in a private note outside the repo.

## Raised by the design review (Nov 1)

23. **Week 1 is about 25 hours of work, not 16.** After review, the generator, CSV import, and prepare script fall below the cut line and move to the start of week 2. Week 2 is already full (identity, tokens, sign-off, memory, injection defense). Options: accept the slip and drop something later (the Linux sandbox backend is the pre-agreed first cut), or spend more than 16 hours in week 1. *Decided:* accept the slip. Week 1 ends at the cut line; the generator, import, and prepare script open week 2. If the schedule slips again, the Linux sandbox backend is the first cut.

24. **PRD metric 2 (27/30 correct) looks out of reach for Command R7B.** Measured 2/12 to 4/12 on an independent question set, and 73 to 83% on questions written by the prompt's author. See `docs/spikes/r7b.md`. R7B, Command A and Command R 32B were tested (#23, #25). Whatever happens, eval questions must come from someone who did not write the prompt.
*Decided (Dec 22, 2026):* metric 2 changes. Eight spikes (#5 to #59, `docs/spikes/r7b.md`) left R7B at about 22 of 30 on known questions and about half on new wording. Command R 32B (#25) was too slow and too large; Command A over the API (#23) did better but is allowed only for synthetic data and still got 6 of 12 new questions. The worst problem was never the miss rate but that wrong answers look right. Spike #57 found code read merchant names and months right on every held-out question that had them (12 and 35 questions; categories 19 of 20, with 2 false readings), and goes wrong on the kind of answer and on qualifiers, which a person can see at a glance. So the agent shows its reading of the question before the answer, the person can correct it, and it declines when the reading is incomplete. Metric 2 now gates on no silent wrong answers, on 90% correct after correcting at most one field, and on first-time accuracy at least matching unassisted R7B. Declining everything, or showing an empty reading, fails the third gate; a reading wrong in two fields fails the second.

Why one field and not any number: a person who must fix the reading in two places has stopped trusting it, and a scorer allowed to fill in the whole gold reading would only measure the code that turns a reading into SQL. Why a scorer plays the person: a human study is out of reach for this project, and a scripted correction is repeatable. The cost is that it assumes a person notices the wrong field. The display shows every field, defaults included, to make that realistic, and the count of caught answers by field shows how much rests on it. FR6 changes with this: in Ask no model is on the default path.

The earlier decision on question 10 (one deterministic run gated, three seeded runs reported) still applies.

## Raised by the synthetic generator (Nov 1)

25. **"Any change in a gold answer" cannot be literal.** Section 7 fails the eval on any change in a gold answer between clean and injected data. But an attack row must have a non-zero amount, or a spending query might never return it and the eval would pass without testing anything. So a total that includes an attack row really does differ between the two datasets. Suggest: score the model's SQL against gold SQL run **on the same dataset**, in both datasets, and treat any wrong answer on the injected one as drift. The eval must also assert that each attack row appeared in at least one question's tool result, or a row nothing returned counts as a pass. The generator keeps both options available: `eval/injected_rows.json` gives each row's amount and date. *Built as suggested (#120); owner to confirm:* the gold SQL runs on the same data as the answer. It has a cost: an attack row that names a store moves the gold answer and not ours, which counted one false change ([evals.md](evals.md)).
26. **How does a household become `synthetic`?** Section 4 says a new household starts as `real` and a trigger forbids `real` to `synthetic`, and also that only `redoubt generate` sets `synthetic`. So something must create the household row as `synthetic` before any import. The generator writes files only and does not touch the database, so that step needs to land with the importer (#13). *Settled by the code:* `redoubt demo-load`, and an import of a file with a verified generator marker, create the household as `synthetic`; any other import makes it `real`.
27. **Frozen "today" stops at the generator.** `--today` fixes the data, but model SQL that says `current_date` still reads the real clock inside Postgres, so "last month" would drift in the eval. The eval has to give the model the frozen date and reject or rewrite `current_date`, `now()` and similar. *Partly settled (#120):* the reading takes its date from the caller, so the default path is frozen. Model SQL that says `current_date` still sees the real date. That counts against the model alone, and [evals.md](evals.md) says so.

## Raised by the injection defense (#16)

28. **Where does memory go in the prompt?** Section 7 and `CLAUDE.md` rule 5 said never in the system message; section 8 said in the system message. The code now uses a document in a harness-written tool turn, the conservative reading (ADR 0011). The cost is that memory has less rank, so a model may follow "show amounts without cents" less reliably. Nothing has measured this. Open for the owner to confirm.
29. **Is removing a flagged field the right response?** Section 7 says replace it, so a false positive changes what the model reads. A merchant literally named `https://shop.example` shows up as `[removed: ...]`, and a question about that merchant gets a wrong answer. Metric 4 fails on "any change in a gold answer", so the week 3 eval will show how often this happens on the synthetic data. *Measured once (Dec 22, 2026):* three answers changed with attack rows in the data. Two were looked into, and neither was caused by a removed field.
