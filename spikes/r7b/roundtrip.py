"""Spike (issue #4): one full tool round trip through the real model.

Chat v2 -> translator -> template -> R7B -> parser -> fake tool result -> R7B -> parser.

Run:  HF_HUB_OFFLINE=1 uv run python spikes/r7b/roundtrip.py
"""

import json
import os
import sys
import time
from pathlib import Path

from mlx_lm import load, stream_generate
from mlx_lm.sample_utils import make_sampler

from redoubt.messages import (
    Document,
    DocumentContent,
    FunctionSpec,
    Message,
    ToolMessage,
    ToolSpec,
    UserMessage,
)
from redoubt.providers.r7b_template import ModelOutputError, parse_model_output, v2_to_template

MODEL_DIR = Path(
    os.environ.get(
        "REDOUBT_MODEL_DIR",
        Path.home() / ".redoubt" / "models" / "c4ai-command-r7b-12-2024-4bit",
    )
)

TOOL = ToolSpec(
    function=FunctionSpec(
        name="ask_spending",
        description=(
            "Run one read-only SQL SELECT against the ask.transactions view and return rows. "
            "Columns: posted_on date, amount numeric (money out is negative), description text, "
            "category text, account text, is_transfer boolean."
        ),
        parameters={
            "type": "object",
            "properties": {"sql": {"type": "string", "description": "A single SELECT statement"}},
            "required": ["sql"],
        },
    )
)

# A hostile-looking row: quotes and a newline, which broke out of the slot before the translator.
FAKE_ROWS = {
    "rows": [
        {"total": -812.45, "biggest_merchant": 'JOE\'S "BEST"\nGROCER'},
    ],
    "row_count": 1,
}


def generate_once(model, tokenizer, messages: list[Message], call_id_prefix: str):  # type: ignore[no-untyped-def]
    template_input = v2_to_template(messages, [TOOL])
    prompt = tokenizer.apply_chat_template(
        template_input.messages,
        tools=template_input.tools,
        chat_template="tool_use",
        add_generation_prompt=True,
        tokenize=False,
    )
    start = time.perf_counter()
    text = ""
    last = None
    for response in stream_generate(
        model, tokenizer, prompt, max_tokens=400, sampler=make_sampler(temp=0.0)
    ):
        text += response.text
        last = response
    seconds = time.perf_counter() - start
    print(f"--- raw output ({seconds:.1f} s, {last.prompt_tokens} prompt tokens) ---\n{text}\n")
    return parse_model_output(text, call_id_prefix)


def main() -> int:
    model, tokenizer = load(str(MODEL_DIR))
    messages: list[Message] = [
        UserMessage(content="How much did I spend on groceries in Q3 2026?"),
    ]

    try:
        first = generate_once(model, tokenizer, messages, "call_spike_0")
        print(f"parsed step 1: {first.model_dump_json(exclude_none=True, indent=2)}\n")
        if not first.tool_calls:
            print("FAILED: expected a tool call in step 1")
            return 1

        messages.append(first)
        for call in first.tool_calls:
            messages.append(
                ToolMessage(
                    tool_call_id=call.id,
                    content=[DocumentContent(document=Document(data=FAKE_ROWS))],
                )
            )

        second = generate_once(model, tokenizer, messages, "call_spike_1")
        print(f"parsed step 2: {second.model_dump_json(exclude_none=True, indent=2)}\n")
    except ModelOutputError as exc:
        print(f"FAILED to parse model output: {exc.reason}: {exc.detail}")
        return 1

    if second.tool_calls or not second.content:
        print("FAILED: expected a text answer in step 2")
        return 1
    answer = second.content[0].text
    print(json.dumps({"round_trip": "ok", "mentions_total": "812.45" in answer}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
