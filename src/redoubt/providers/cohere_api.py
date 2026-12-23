"""Command A, over Cohere's API. The only code in Redoubt that sends data off this computer.

It decides nothing. `routing.Router` decides, before every call, whether it may be used.
See docs/technical-design.md section 4.
"""

import json
import time
from collections.abc import Callable, Mapping
from typing import Annotated, Any
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from redoubt.messages import AssistantMessage, FunctionCall, TextContent, ToolCall
from redoubt.providers.base import (
    ChatRequest,
    ChatResponse,
    ModelOutputError,
    ProviderError,
    Route,
    Usage,
)

URL = "https://api.cohere.com/v2/chat"
MODEL = "command-a-03-2025"
MAX_REPLY_BYTES = 1_000_000
DEFAULT_TIMEOUT = 60.0


class _Reply(BaseModel):
    """Cohere may add fields at any time, so unlike our own shapes these ignore the unknown."""

    model_config = ConfigDict(extra="ignore")


class _Function(_Reply):
    name: str
    arguments: str


class _Call(_Reply):
    function: _Function


class _Part(_Reply):
    type: str
    text: str = ""


class _Message(_Reply):
    content: list[_Part] | None = None
    tool_plan: str | None = None
    tool_calls: list[_Call] | None = None


# The API sends counts as decimals. They go in the ledger, so one that is missing, negative, not a
# number or absurd makes the reply unusable.
_Count = Annotated[float, Field(ge=0, le=10_000_000, allow_inf_nan=False)]


class _Tokens(_Reply):
    input_tokens: _Count
    output_tokens: _Count


class _Usage(_Reply):
    tokens: _Tokens


class _Body(_Reply):
    message: _Message
    finish_reason: str
    usage: _Usage


class CohereProvider:
    """A `ModelProvider` for the API route. One request for each call: no retries."""

    name = f"cohere:{MODEL}"
    route: Route = "api"

    def __init__(
        self,
        key: str,
        *,
        transport: httpx.BaseTransport | None = None,  # tests pass one that never connects
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._key = key
        self._transport = transport
        self._clock = clock

    def chat(self, request: ChatRequest) -> ChatResponse:
        body: dict[str, Any] = {
            "model": MODEL,
            "messages": [m.model_dump(exclude_none=True) for m in request.messages],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }
        if request.tools:
            body["tools"] = [tool.model_dump() for tool in request.tools]
        if request.seed is not None:
            body["seed"] = request.seed
        timeout = DEFAULT_TIMEOUT if request.timeout_seconds is None else request.timeout_seconds
        if timeout <= 0:
            raise ProviderError("there is no time left to ask the cloud model")
        content = json.dumps(body).encode()
        # What a failed request is counted as: it may be billed, and nothing says how much. About
        # four characters make a token, so this is a guess, on the high side for the input alone.
        guess = Usage(tokens_in=len(content) // 3, tokens_out=0)
        started = self._clock()
        try:
            raw = self._send(content, timeout, started)
        except ProviderError as error:
            error.usage = guess
            raise
        latency_ms = int((self._clock() - started) * 1000)
        try:
            reply = _Body.model_validate_json(raw)
        except ValidationError:  # its text would quote the reply
            unreadable = ProviderError("the cloud model's reply is not in the expected form")
            unreadable.usage = guess
            raise unreadable from None
        used = Usage(
            tokens_in=int(reply.usage.tokens.input_tokens),
            tokens_out=int(reply.usage.tokens.output_tokens),
        )
        if reply.finish_reason == "MAX_TOKENS":  # the model's own doing, so it gets one repair
            cut_off = ModelOutputError("truncated", "the cloud model's reply was cut off", "")
            cut_off.usage = used
            raise cut_off
        if reply.finish_reason not in ("COMPLETE", "STOP_SEQUENCE", "TOOL_CALL"):
            failed = ProviderError("the cloud model could not finish its reply")
            failed.usage = used
            raise failed
        return ChatResponse(message=_message(reply.message), usage=used, latency_ms=latency_ms)

    def _send(self, content: bytes, timeout: float, started: float) -> bytes:
        # trust_env=False: a proxy or a .netrc named in the environment gets no say in where this
        # goes. httpx follows no redirect unless told to, so the key goes to this address only.
        client = httpx.Client(transport=self._transport, timeout=timeout, trust_env=False)
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        try:
            with client, client.stream("POST", URL, content=content, headers=headers) as response:
                if response.status_code != 200:
                    raise ProviderError(_status(response.status_code))
                received = bytearray()
                for chunk in response.iter_bytes():
                    received += chunk
                    if len(received) > MAX_REPLY_BYTES:
                        raise ProviderError("the cloud model's reply is too large")
                    # httpx limits the wait for each piece, not for all of them together.
                    # Known limit: a server that drips its headers is not stopped by this.
                    if self._clock() - started > timeout:
                        raise ProviderError(f"the cloud model ran past the {timeout:.0f} s limit")
                return bytes(received)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as error:
            # Only its type: the message could quote the request or a header.
            raise ProviderError(
                f"the request to the cloud model failed: {type(error).__name__}"
            ) from None


def _status(code: int) -> str:
    known = {401: "the API key was refused", 429: "too many requests, or the key's limit is used"}
    return f"the cloud model refused the request (HTTP {code}{_said(known.get(code))})"


def _said(text: str | None) -> str:
    return "" if text is None else f": {text}"


def _message(message: _Message) -> AssistantMessage:
    prefix = f"call_{uuid4().hex[:12]}"  # our own ids, as for the local model
    content = [TextContent(text=part.text) for part in message.content or [] if part.text]
    tool_calls = [
        ToolCall(
            id=f"{prefix}_{number}",
            function=FunctionCall(name=call.function.name, arguments=call.function.arguments),
        )
        for number, call in enumerate(message.tool_calls or [])
    ]
    return AssistantMessage(
        content=content or None, tool_plan=message.tool_plan, tool_calls=tool_calls or None
    )


def api_provider(environment: Mapping[str, str]) -> CohereProvider | None:
    """None without a key. A key with a space or a line break in it could not be a header."""
    key = environment.get("COHERE_API_KEY", "").strip()
    usable = key.isascii() and key.isprintable() and " " not in key
    return CohereProvider(key) if key and usable else None
