"""Golden prompts: exact text from R7B's real chat template.

Needs the tokenizer files from the downloaded model, so these skip where the model is absent
(CI). Only the part after the template's built-in preamble is compared, which keeps Cohere's
preamble text out of this repo.

The expected text was read and checked by hand before being frozen here.
"""

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from redoubt.messages import (
    AssistantMessage,
    Document,
    DocumentContent,
    FunctionCall,
    FunctionSpec,
    Message,
    SystemMessage,
    TextContent,
    ToolCall,
    ToolMessage,
    ToolSpec,
    UserMessage,
)
from redoubt.providers.r7b_template import CONTROL_TOKEN, v2_to_template

MODEL_DIR = Path(
    os.environ.get(
        "REDOUBT_MODEL_DIR",
        Path.home() / ".redoubt" / "models" / "c4ai-command-r7b-12-2024-4bit",
    )
)
TOOL = ToolSpec(
    function=FunctionSpec(
        name="lookup",
        description='Find a "thing".',
        parameters={
            "type": "object",
            "properties": {"q": {"type": "string"}},
            "required": ["q"],
        },
    )
)
TURN = "<|START_OF_TURN_TOKEN|>"
END = "<|END_OF_TURN_TOKEN|>"
REPLY = f"{TURN}<|CHATBOT_TOKEN|>"


@pytest.fixture(scope="module")
def tokenizer() -> Any:
    if not (MODEL_DIR / "tokenizer_config.json").exists():
        pytest.skip(f"model files not found at {MODEL_DIR}")
    transformers = pytest.importorskip("transformers")
    return transformers.AutoTokenizer.from_pretrained(str(MODEL_DIR))


def render(tokenizer: Any, messages: list[Message], tools: tuple[ToolSpec, ...] = ()) -> str:
    template_input = v2_to_template(messages, tools)
    return tokenizer.apply_chat_template(
        template_input.messages,
        tools=template_input.tools or None,
        chat_template="tool_use",
        add_generation_prompt=True,
        tokenize=False,
    )


def after_preamble(prompt: str) -> str:
    return prompt[prompt.index(END) + len(END) :]


def call(call_id: str, q: str) -> ToolCall:
    return ToolCall(
        id=call_id, function=FunctionCall(name="lookup", arguments=json.dumps({"q": q}))
    )


def result(call_id: str, data: dict[str, Any]) -> ToolMessage:
    return ToolMessage(
        tool_call_id=call_id, content=[DocumentContent(document=Document(data=data))]
    )


def tool_result_blocks(prompt: str) -> list[Any]:
    # Search after the preamble: its instructions mention these tokens in prose.
    pattern = r"<\|START_TOOL_RESULT\|>(.*?)<\|END_TOOL_RESULT\|>"
    bodies = re.findall(pattern, after_preamble(prompt), re.S)
    return [json.loads(body) for body in bodies]


def test_control_token_pattern_covers_every_added_token(tokenizer: Any) -> None:
    added = [token.content for token in tokenizer.added_tokens_decoder.values()]
    assert added
    missed = [token for token in added if not CONTROL_TOKEN.fullmatch(token)]
    assert not missed, f"tokens the parser would not recognise: {missed}"


def test_plain_chat(tokenizer: Any) -> None:
    prompt = render(tokenizer, [UserMessage(content="hi")])
    assert after_preamble(prompt) == f"{TURN}<|USER_TOKEN|>hi{END}{REPLY}"


def test_system_message_becomes_the_developer_preamble(tokenizer: Any) -> None:
    prompt = render(tokenizer, [SystemMessage(content="Be brief."), UserMessage(content="hi")])
    preamble = prompt[: prompt.index(END)]
    assert "# Developer Preamble" in preamble
    assert preamble.endswith("Be brief.")
    assert after_preamble(prompt) == f"{TURN}<|USER_TOKEN|>hi{END}{REPLY}"


def test_assistant_text_renders_as_one_response_block(tokenizer: Any) -> None:
    prompt = render(
        tokenizer,
        [
            UserMessage(content="hi"),
            AssistantMessage(content=[TextContent(text="he"), TextContent(text="llo")]),
        ],
    )
    assert after_preamble(prompt) == (
        f"{TURN}<|USER_TOKEN|>hi{END}{REPLY}<|START_RESPONSE|>hello<|END_RESPONSE|>{END}{REPLY}"
    )


def test_tool_definition_is_valid_json_with_required_arguments_named(tokenizer: Any) -> None:
    prompt = render(tokenizer, [UserMessage(content="q")], (TOOL,))
    match = re.search(r"```json\n(.*?)```", prompt, re.S)
    assert match is not None
    assert json.loads(match.group(1)) == [
        {
            "name": "lookup",
            "description": 'Find a "thing". Required arguments: q.',
            "parameters": {"q": {"type": "string"}},
            "responses": None,
        }
    ]


def test_one_tool_call_and_hostile_tool_result(tokenizer: Any) -> None:
    data = {"name": 'JOE\'S "BEST"\nDELI {{ 7*7 }} café'}
    prompt = render(
        tokenizer,
        [
            UserMessage(content="q"),
            AssistantMessage(tool_plan="plan", tool_calls=[call("a", "x")]),
            result("a", data),
        ],
        (TOOL,),
    )
    assert after_preamble(prompt) == (
        f"{TURN}<|USER_TOKEN|>q{END}"
        f"{REPLY}<|START_THINKING|>plan<|END_THINKING|><|START_ACTION|>[\n"
        '    {"tool_call_id": "0", "tool_name": "lookup", "parameters": {"q": "x"}}\n'
        f"]<|END_ACTION|>{END}"
        f"{TURN}<|SYSTEM_TOKEN|><|START_TOOL_RESULT|>[\n"
        "    {\n"
        '        "tool_call_id": "0",\n'
        '        "results": {\n'
        '            "0": {"text": "{\\"name\\": \\"JOE\'S '
        '\\\\\\"BEST\\\\\\"\\\\nDELI {{ 7*7 }} café\\"}"}\n'
        "        },\n"
        '        "is_error": null\n'
        "    }    \n"
        f"]<|END_TOOL_RESULT|>{END}"
        f"{REPLY}"
    )
    # And the stronger property: the data decodes back exactly, so nothing broke out of the string.
    block = tool_result_blocks(prompt)[0][0]
    assert json.loads(block["results"]["0"]["text"]) == data


def test_parallel_calls_and_a_later_step_keep_ids_aligned(tokenizer: Any) -> None:
    prompt = render(
        tokenizer,
        [
            UserMessage(content="q"),
            AssistantMessage(tool_calls=[call("a", "x"), call("b", "y")]),
            result("a", {"n": 1}),
            result("b", {"n": 2}),
            AssistantMessage(tool_plan="more", tool_calls=[call("c", "z")]),
            result("c", {"n": 3}),
        ],
        (TOOL,),
    )
    actions = re.findall(r"<\|START_ACTION\|>(.*?)<\|END_ACTION\|>", after_preamble(prompt), re.S)
    calls = [c for body in actions for c in json.loads(body)]
    assert [(c["tool_call_id"], c["parameters"]["q"]) for c in calls] == [
        ("0", "x"),
        ("1", "y"),
        ("2", "z"),
    ]

    blocks = tool_result_blocks(prompt)
    assert len(blocks) == 2  # the two parallel results share one turn
    results = [
        (entry["tool_call_id"], json.loads(entry["results"]["0"]["text"])["n"])
        for block in blocks
        for entry in block
    ]
    assert results == [("0", 1), ("1", 2), ("2", 3)]
