# ADR 0006: A local classifier tier for categorization

Status: accepted, Nov 1, 2026

## Decision

The categorizer agent uses three tiers, cheapest first:

| Tier | Handles | How |
|---|---|---|
| 1. Rules | Merchants a member has confirmed | Exact / prefix / contains match on the normalized description |
| 2. Classifier | Noisy variants of known merchants (`AMZN MKTP US*2K3`) | Character n-gram TF-IDF + logistic regression (scikit-learn), trained on approved categories |
| 3. Command R7B | Low classifier confidence, or merchants never seen | Batched prompts, about 20 transactions each |

Tier 2 sits behind a small `Classifier` interface so other models can be swapped in and measured.

## Why

- **Speed.** Tier 2 classifies 500 transactions in milliseconds, so NFR 3 (500 in under 5 minutes) no longer depends on the LLM.
- **Learning from corrections.** Retraining on all approved categories takes under a second. A correction helps the very next import, which is what user story 3 asks for.
- **Real confidence.** Logistic regression gives probabilities that can be calibrated. An LLM's self-reported confidence is a guess.
- **Nothing to hijack.** The classifier reads text but cannot follow instructions, so an injected merchant name has no lever on it.
- **The LLM keeps the job only it can do:** knowing that an unseen "SOBEYS #412" is a grocery store.

## "Cohere models only"

The PRD says every model call goes to a Cohere model. We read that as covering **pretrained models** (anything with weights trained by someone else). A linear classifier trained from scratch, on the member's own approved data, on their own machine, is statistics on their data rather than a third-party model. The README states this reading so a reviewer does not have to guess.

## Data and leakage

On day one there are no approved categories. The classifier starts from the synthetic training split. The held-out merchant list used by the metric 1 eval is **never** in any training data, and a test asserts it. Without that, the 90% number would be circular again (prd-questions #11).

## Rejected for v1, kept as an experiment: Laya

Laya (Convai Innovations, Sept 2026, Apache 2.0) is a 421M-parameter ModernBERT encoder that returns probabilities over options in one pass. It suits this task, but:

- Its base model scores 0.362 zero-shot. Its headline 0.766 is from a version fine-tuned on that benchmark's own training split. It needs fine-tuning, so a PyTorch training pipeline.
- It is a pretrained third-party model, so it clearly breaks "Cohere models only" and would need a PRD change.
- It adds a second neural model and PyTorch, undoing ADR 0002's reasoning.
- It is weeks old; most benchmark claims are from secondary write-ups.

**Experiment, after v1:** if tiers 1 to 3 miss 90% on held-out merchants, fine-tune Laya as a tier 2 `Classifier` and publish before-and-after accuracy and latency, like the 32B model experiment.

**Tested for a different task, Dec 21, 2026 (#59).** Laya's typed-decisions checkpoint, zero-shot, was tried for reading the question in the question-answering path (kind of answer and qualifiers), not for categorization. It labelled the kind of answer right on 17 of 40 held-out questions, against 26 for word rules with an R7B fallback and 22 for always answering "total", and made 5 false qualifier readings. Results in `docs/spikes/r7b.md`, seventh measurement. This does not change the categorization decision above; the fine-tuning experiment still stands.

## Cost

scikit-learn brings numpy (already present via MLX) and scipy (large). The alternative, a hand-written naive Bayes classifier in about 60 lines, was rejected: likely less accurate, and scikit-learn is the standard tool worth learning. About 2 hours in week 2.
