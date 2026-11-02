# Spike: `split_special_tokens=True`

**Result: not adopted.** It leaves 29 of R7B's 41 added tokens as real tokens, including all of the ones that start an action or a turn. Escaping in `injection.sanitize()` stays the control.

## The question

Technical design section 7 asked whether tokenizing data with `split_special_tokens=True`, then assembling token ids directly, would be a stronger defense than escaping. If it worked, data could never produce a control token, by construction.

## What was measured

Tokenizer files only, no model: `c4ai-command-r7b-12-2024-4bit`, transformers 5.22.1, tokenizers 0.23.3. Each added token was tokenized alone with `add_special_tokens=False`.

| Mode | Added tokens that still produce their token id |
|---|---|
| Default | 41 of 41 |
| `split_special_tokens=True` | 29 of 41 |

The option only affects tokens flagged `special: true`. Twelve are: the eight bare ones (`<PAD>`, `<BOS_TOKEN>`, ...), `<|END_OF_TURN_TOKEN|>`, `<|START_RESPONSE|>`, `<|END_RESPONSE|>`, and `<|NEW_FILE|>`. The tokens that matter most are flagged `special: false`, so they stay tokens: `<|START_OF_TURN_TOKEN|>`, `<|USER_TOKEN|>`, `<|SYSTEM_TOKEN|>`, `<|CHATBOT_TOKEN|>`, `<|START_ACTION|>`, `<|START_TOOL_RESULT|>`, `<|END_TOOL_RESULT|>`, `<|START_THINKING|>`. This is the same trap the design review found in `all_special_tokens`.

`tests/test_injection.py::test_split_special_tokens_is_not_enough_on_its_own` pins this number, so a tokenizer upgrade that changes it will be noticed.

## Why not make it work anyway

Assembling ids would still be the stronger design, but it needs more than a flag:

- Build a tokenizer that has the 29 tokens removed or reflagged for data segments.
- Stop rendering the whole prompt as one string. The template renders one string, and data sits inside that string, so each data segment would have to be cut out, tokenized alone, and spliced back in. That means taking over what the template does.
- Do this for every model. Local Command R 32B and any other tokenizer has its own flags.

That is not simple, so it was not adopted. It is worth another look if escaping ever proves not to be enough, and no such case is known today.

## Not checked

Nothing here ran the model. How the model reacts to escaped text such as `<\|START_ACTION|>` is a question for the injection eval (week 3). The model can still read that text as words.
