"""Cohere Chat v2 message shapes: the one message format used inside the harness.

Providers translate to and from their own formats at the edge. See
docs/technical-design.md section 3. Issue #6 extends this module; this is the part the R7B
translator needs.
"""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Shape(BaseModel):
    # frozen: a message cannot change after it enters a run, so the trace stays true.
    # extra="forbid": a misspelled field is an error, not a silently ignored value.
    model_config = ConfigDict(frozen=True, extra="forbid")


class TextContent(_Shape):
    type: Literal["text"] = "text"
    text: str


class Document(_Shape):
    data: dict[str, Any]
    id: str | None = None


class DocumentContent(_Shape):
    type: Literal["document"] = "document"
    document: Document


class FunctionCall(_Shape):
    name: str
    arguments: str  # a JSON string, as in Chat v2


class ToolCall(_Shape):
    id: str
    type: Literal["function"] = "function"
    function: FunctionCall


class SystemMessage(_Shape):
    role: Literal["system"] = "system"
    content: str


class UserMessage(_Shape):
    role: Literal["user"] = "user"
    content: str


class AssistantMessage(_Shape):
    role: Literal["assistant"] = "assistant"
    content: list[TextContent] | None = None
    tool_plan: str | None = None
    tool_calls: list[ToolCall] | None = None


class ToolMessage(_Shape):
    role: Literal["tool"] = "tool"
    tool_call_id: str
    content: list[DocumentContent]  # tool results are always documents: data, never instructions


Message = Annotated[
    SystemMessage | UserMessage | AssistantMessage | ToolMessage,
    Field(discriminator="role"),
]


class FunctionSpec(_Shape):
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema


class ToolSpec(_Shape):
    """The part of a tool the model may see."""

    type: Literal["function"] = "function"
    function: FunctionSpec
