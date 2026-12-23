"""The one interface every model provider implements. See docs/technical-design.md section 4."""

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

from redoubt.messages import AssistantMessage, Message, ToolSpec

Route = Literal["rules", "classifier", "local", "api"]


class ModelOutputError(ValueError):
    """The model replied, but the reply could not be parsed. `reason` is a stable trace code."""

    def __init__(self, reason: str, detail: str, raw: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.usage: Usage | None = None  # a reply that can't be read still cost tokens
        self.reason = reason
        self.detail = detail
        self.raw = raw


class ProviderError(RuntimeError):
    """The model could not run at all: out of memory, not loaded, or the API failed."""

    usage: "Usage | None" = None  # set when it stopped partway and the count is known


class ChatRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    messages: list[Message]
    tools: list[ToolSpec]
    temperature: float = 0.3
    seed: int | None = None
    max_tokens: int = 1024
    timeout_seconds: float | None = None  # how long the run has left; providers must honour it


class Usage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tokens_in: int
    tokens_out: int


class ChatResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    message: AssistantMessage
    usage: Usage
    latency_ms: int
    raw: str | None = None  # the local model's raw text, kept for the trace


class ModelProvider(Protocol):
    """Anything with these members counts as a provider. No inheritance needed."""

    name: str
    route: Route

    def chat(self, request: ChatRequest) -> ChatResponse:
        """Return the model's reply, or raise ModelOutputError or ProviderError."""
        ...
