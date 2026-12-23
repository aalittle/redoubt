"""Translate between Chat v2 messages and Command R7B's chat template and output format.

Plain Python on purpose: no MLX import, so this runs and is tested on any platform.

The template cannot take Chat v2 shapes directly. See docs/technical-design.md section 4.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from redoubt.messages import (
    AssistantMessage,
    FunctionCall,
    Message,
    SystemMessage,
    TextContent,
    ToolCall,
    ToolMessage,
    ToolSpec,
    UserMessage,
    too_deep,
)
from redoubt.providers.base import ModelOutputError

THINKING = ("<|START_THINKING|>", "<|END_THINKING|>")
ACTION = ("<|START_ACTION|>", "<|END_ACTION|>")
RESPONSE = ("<|START_RESPONSE|>", "<|END_RESPONSE|>")
END_OF_TURN = "<|END_OF_TURN_TOKEN|>"

# Every shape of added token in R7B's vocabulary: <|...|>, including ones with digits like
# <|USER_0_TOKEN|>, and the bare ones like <BOS_TOKEN>. tests/test_r7b_golden.py checks this
# against the real tokenizer.
CONTROL_TOKEN = re.compile(
    r"(<\|[A-Z0-9_]+\|>|<(?:PAD|UNK|CLS|SEP|MASK_TOKEN|BOS_TOKEN|EOS_TOKEN|EOP_TOKEN)>)"
)

# The only control-token orders a well-formed reply can have.
_VALID_SEQUENCES: tuple[tuple[str, ...], ...] = (
    ACTION,
    RESPONSE,
    THINKING + ACTION,
    THINKING + RESPONSE,
)


class TranslationError(ValueError):
    """The harness built a conversation the template cannot represent. A harness bug."""


@dataclass(frozen=True)
class TemplateInput:
    """What `tokenizer.apply_chat_template` takes."""

    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]


def escape_for_quoted_slot(text: str) -> str:
    """Escape text for a slot the template wraps in double quotes without escaping it.

    json.dumps gives a quoted JSON string; [1:-1] removes the quotes the template adds itself.
    """
    return json.dumps(text, ensure_ascii=False)[1:-1]


def _tool_to_template(tool: ToolSpec) -> dict[str, Any]:
    fn = tool.function
    # The template renders only parameters.properties, so the model never sees `required`.
    required: list[str] = fn.parameters.get("required", [])
    description = fn.description
    if required:
        description += f" Required arguments: {', '.join(required)}."
    return {
        "type": "function",
        "function": {
            "name": fn.name,
            "description": escape_for_quoted_slot(description),  # also an unescaped quoted slot
            "parameters": {"properties": fn.parameters.get("properties", {})},
        },
    }


def _tool_result_text(message: ToolMessage) -> str:
    data = [item.document.data for item in message.content]
    payload = data[0] if len(data) == 1 else data
    return escape_for_quoted_slot(json.dumps(payload, ensure_ascii=False))


def _assistant_to_template(message: AssistantMessage) -> dict[str, Any]:
    if message.tool_calls:
        calls: list[dict[str, Any]] = []
        for call in message.tool_calls:
            try:
                arguments = json.loads(call.function.arguments)
            except json.JSONDecodeError as exc:
                raise TranslationError(f"tool call {call.id}: arguments are not JSON") from exc
            if not isinstance(arguments, dict):
                raise TranslationError(f"tool call {call.id}: arguments are not an object")
            # The template applies tojson, so a JSON string here would be encoded twice.
            calls.append(
                {"id": call.id, "function": {"name": call.function.name, "arguments": arguments}}
            )
        # Without this the template renders the Python value None as the text "None".
        return {"role": "assistant", "tool_plan": message.tool_plan or "", "tool_calls": calls}
    if not message.content:
        raise TranslationError("assistant message has neither text nor tool calls")
    return {"role": "assistant", "content": "".join(part.text for part in message.content)}


def v2_to_template(messages: Sequence[Message], tools: Sequence[ToolSpec] = ()) -> TemplateInput:
    """Convert a Chat v2 conversation into what R7B's template can render correctly."""
    rendered: list[dict[str, Any]] = []
    seen_call_ids: set[str] = set()
    awaiting_results: set[str] = set()

    for index, message in enumerate(messages):
        if not isinstance(message, ToolMessage) and awaiting_results:
            raise TranslationError(f"no result for tool calls: {sorted(awaiting_results)}")
        match message:
            case SystemMessage():
                # A first system message becomes the "Developer Preamble", which the template
                # says outranks everything. A later one becomes a mid-conversation system turn.
                if index != 0:
                    raise TranslationError("a system message is only allowed first")
                rendered.append({"role": "system", "content": message.content})
            case UserMessage():
                rendered.append({"role": "user", "content": message.content})
            case AssistantMessage():
                for call in message.tool_calls or []:
                    if call.id in seen_call_ids:
                        # The template maps results to calls by id; a repeat would misattribute.
                        raise TranslationError(f"duplicate tool call id: {call.id}")
                    seen_call_ids.add(call.id)
                    awaiting_results.add(call.id)
                rendered.append(_assistant_to_template(message))
            case ToolMessage():
                if message.tool_call_id not in awaiting_results:
                    raise TranslationError(f"unexpected tool result: {message.tool_call_id}")
                awaiting_results.remove(message.tool_call_id)
                rendered.append(
                    {
                        "role": "tool",
                        "tool_call_id": message.tool_call_id,
                        "content": _tool_result_text(message),
                    }
                )

    if awaiting_results:
        raise TranslationError(f"no result for tool calls: {sorted(awaiting_results)}")
    return TemplateInput(messages=rendered, tools=[_tool_to_template(t) for t in tools])


class _RawToolCall(BaseModel):
    # tool_call_id is ignored on purpose: the harness assigns its own ids.
    model_config = ConfigDict(extra="ignore")
    tool_name: str = Field(min_length=1)
    parameters: dict[str, Any]


_RAW_TOOL_CALLS = TypeAdapter(list[_RawToolCall])


def _parse_action(body: str, call_id_prefix: str, raw: str) -> list[ToolCall]:
    try:
        body_json = json.loads(body)
        if too_deep(body_json):
            raise ModelOutputError("bad_action_json", "nested too deep", raw)
        parsed = _RAW_TOOL_CALLS.validate_python(body_json)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ModelOutputError("bad_action_json", str(exc), raw) from exc
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False)
        )
        raise ModelOutputError("bad_action_shape", problems, raw) from exc
    if not parsed:
        raise ModelOutputError("empty_action", "the action block lists no tool calls", raw)
    # JSON escapes can hide a token from the check on the raw text, so look again after decoding.
    for call in parsed:
        decoded = call.tool_name + json.dumps(call.parameters, ensure_ascii=False)
        if CONTROL_TOKEN.search(decoded):
            raise ModelOutputError("bad_structure", "a control token inside a tool call", raw)
    return [
        ToolCall(
            id=f"{call_id_prefix}_{index}",
            function=FunctionCall(
                name=call.tool_name,
                arguments=json.dumps(call.parameters, ensure_ascii=False),
            ),
        )
        for index, call in enumerate(parsed)
    ]


def parse_model_output(raw: str, call_id_prefix: str) -> AssistantMessage:
    """Parse R7B's reply into a Chat v2 assistant message, or raise ModelOutputError.

    Strict on purpose. A reply must contain exactly the expected control tokens in the expected
    order, so text that smuggles in a second action block, or a token inside a SQL string, is
    rejected rather than half understood. `call_id_prefix` must be unique per model call.
    """
    text = raw.strip()
    if text.endswith(END_OF_TURN):
        text = text[: -len(END_OF_TURN)].rstrip()

    # split with a capture group alternates: text, token, text, token, ..., text
    pieces = CONTROL_TOKEN.split(text)
    tokens = tuple(pieces[1::2])
    bodies = pieces[0::2]

    if not tokens:
        raise ModelOutputError("no_markers", "reply has no control tokens", raw)
    if tokens not in _VALID_SEQUENCES:
        if any(tokens == seq[: len(tokens)] for seq in _VALID_SEQUENCES):
            raise ModelOutputError("truncated", f"reply stopped after {tokens[-1]}", raw)
        raise ModelOutputError("bad_structure", f"unexpected control tokens: {tokens}", raw)

    # bodies[i + 1] is the text after tokens[i]. Text between blocks must be blank.
    outside = bodies[0::2]
    if any(part.strip() for part in outside):
        raise ModelOutputError("bad_structure", "text outside the control blocks", raw)

    has_thinking = tokens[0] == THINKING[0]
    plan = bodies[1].strip() if has_thinking else None
    body = bodies[3] if has_thinking else bodies[1]

    if tokens[-1] == ACTION[1]:
        return AssistantMessage(tool_plan=plan, tool_calls=_parse_action(body, call_id_prefix, raw))
    if not body.strip():
        raise ModelOutputError("empty_response", "the response block is empty", raw)
    return AssistantMessage(tool_plan=plan, content=[TextContent(text=body.strip())])
