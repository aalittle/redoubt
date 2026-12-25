# ADR 0041: Another local model can be measured through a server on this computer

Status: proposed

## Context

Redoubt runs one local model, Command R7B, through mlx-lm ([ADR 0002](0002-single-local-model.md)). Its category guesses miss the goal: 344 of 500 right, against 450. Whether a newer model does better is a question for the evals, not for an opinion.

The first candidate is Cohere's North Mini Code 1.0: 30B parameters with 3B active, Apache 2.0, trained for coding. mlx-lm 0.32.2, the newest release on Dec 24, 2026, has no support for its architecture. llama.cpp does, and so may programs built on it, such as LM Studio.

## Decision

- **A provider for a server on this computer**, with the OpenAI-style chat API that these programs share. No new dependency.
- **Only 127.0.0.1.** The options are a model's name and a port. There is no way to give an address, so a typing mistake can't send a household's data to another computer.
- **Only for measuring.** `redoubt evals` and `redoubt categorize --compare` take it. Ask, Review and suggestions stay on Command R7B.
- **A reply from another model is an error.** Some servers answer with whatever they have loaded, and a score must not go to the wrong model.
- **The same prompts, tools and temperature as Command R7B**, so that only the model differs. It gets 4,096 more tokens, because it may think first. In the evals the run's 60 seconds stay, since a slower answer is no use on the page.
- **`--compare` gives each question 180 seconds**, for whichever model it asks (added Dec 25, 2026). In its first run, North Mini was cut off at 60 seconds on both questions that had ten stores and the household's examples. Each cut counted as ten stores with no answer, so the score said nothing about the examples. Writing all the tokens it may use would take it about 144 seconds.

## Rejected

- **A fork of mlx-lm that knows the architecture.** It would replace the library that Redoubt depends on with one person's branch.
- **Any address, with a warning.** The promise that data stays on this computer is worth more than the convenience.
- **Switching the default now.** Nothing has been measured, and at 18 GB or more the model is over the PRD's 16 GB limit. Switching needs its own decision, with numbers.

## Consequences

- The other program gets store names when `--compare` is used. Redoubt can't see whether it logs them, or passes them to a linked computer. The evals use only made-up data.
- "Connections that would leave this machine" in the evals still counts Redoubt's own, not the other program's.
- A model served in GGUF form is not the same quantization as one in MLX, so a score belongs to the file that was measured. Write its name down with the result.
- A score from `--compare` may come from answers too slow for the page, which still stops at 60 seconds. Moving a model from there to the page needs its time per question as well as its score.
- The recommended temperature for North Mini is 1.0, and the categorizer uses 0. A poor score may partly be that.
