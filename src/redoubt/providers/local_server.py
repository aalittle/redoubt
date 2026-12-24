"""A model that another program on this computer serves, such as LM Studio or llama.cpp's server.

For measuring a model that mlx-lm can't load against the one Redoubt uses. The program must speak
the OpenAI-style chat API. Redoubt only ever connects to 127.0.0.1: the person chooses a port and
a model, never an address. See ADR 0041.
"""

import argparse
import json
import re
import time
from collections.abc import Callable
from typing import Annotated, Any
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from redoubt.injection import strip_controls
from redoubt.messages import (
    AssistantMessage,
    FunctionCall,
    Message,
    TextContent,
    ToolCall,
    ToolMessage,
)
from redoubt.providers.base import (
    ChatRequest,
    ChatResponse,
    ModelOutputError,
    ModelProvider,
    ProviderError,
    Route,
    Usage,
)

HOST = "127.0.0.1"
DEFAULT_PORT = 1234  # LM Studio's
MAX_REPLY_BYTES = 1_000_000
DEFAULT_TIMEOUT = 60.0
# A model may think before it answers, and those tokens count too. The run's time still limits it.
ROOM_TO_THINK = 4096
MODEL_NAME = re.compile(r"[\w.@:/-]{1,120}", re.ASCII)

_THOUGHT_ENDS = ("<|END_THINKING|>", "</think>")
_THOUGHT_STARTS = ("<|START_THINKING|>", "<think>")
# What a server may leave around the answer when it doesn't know the model's own format.
_WRAPPING = re.compile(r"<\|(?:START|END)_(?:TEXT|RESPONSE)\|>|<\|END_OF_TURN_TOKEN\|>")


class _Reply(BaseModel):
    """Servers differ in what else they send, so these ignore the unknown."""

    model_config = ConfigDict(extra="ignore")


class _Function(_Reply):
    name: str
    arguments: str


class _Call(_Reply):
    function: _Function


class _Said(_Reply):
    content: str | None = None
    tool_calls: list[_Call] | None = None


class _Choice(_Reply):
    message: _Said
    finish_reason: str | None = None


_Count = Annotated[int, Field(ge=0, le=10_000_000)]


class _Usage(_Reply):
    prompt_tokens: _Count
    completion_tokens: _Count


class _Body(_Reply):
    model: str | None = None
    choices: list[_Choice] = Field(min_length=1)
    usage: _Usage


class LocalServerProvider:
    """A `ModelProvider` for the local route. One request for each call: no retries."""

    route: Route = "local"

    def __init__(
        self,
        model: str,
        port: int = DEFAULT_PORT,
        *,
        transport: httpx.BaseTransport | None = None,  # tests pass one that never connects
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = f"server:{model}"
        self._model = model
        self._url = f"http://{HOST}:{port}/v1/chat/completions"
        self._port = port
        self._transport = transport
        self._clock = clock

    def chat(self, request: ChatRequest) -> ChatResponse:
        started = self._clock()
        timeout = DEFAULT_TIMEOUT if request.timeout_seconds is None else request.timeout_seconds
        if timeout <= 0:
            raise ProviderError("there is no time left to ask the model")
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [_plain(message) for message in request.messages],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens + ROOM_TO_THINK,
            "stream": False,
        }
        if request.tools:
            body["tools"] = [tool.model_dump() for tool in request.tools]
        if request.seed is not None:
            body["seed"] = request.seed
        raw = self._send(json.dumps(body).encode(), timeout, started)
        latency_ms = int((self._clock() - started) * 1000)
        try:
            reply = _Body.model_validate_json(raw)
        except ValidationError:  # its text would quote the reply
            raise ProviderError("the model server's reply is not in the expected form") from None
        used = Usage(tokens_in=reply.usage.prompt_tokens, tokens_out=reply.usage.completion_tokens)
        if reply.model is not None and reply.model != self._model:
            # Some servers answer with whatever they have loaded. A score must not go to the wrong
            # model. A server that repeats the name it was given can't be caught this way.
            other = strip_controls(reply.model)[:120]
            wrong = ProviderError(f"asked for the model {self._model}, and {other} answered")
            wrong.usage = used
            raise wrong
        said = reply.choices[0].message
        try:
            if reply.choices[0].finish_reason == "length":
                raise ModelOutputError("truncated", "the reply was cut off", said.content or "")
            message = _message(said)
        except ModelOutputError as error:
            error.usage = used
            raise
        return ChatResponse(message=message, usage=used, latency_ms=latency_ms, raw=said.content)

    def _send(self, content: bytes, timeout: float, started: float) -> bytes:
        # trust_env=False: a proxy named in the environment gets no say in where this goes, and
        # httpx follows no redirect unless told to. So nothing goes to another computer from here.
        client = httpx.Client(transport=self._transport, timeout=timeout, trust_env=False)
        headers = {"Content-Type": "application/json"}
        try:
            with (
                client,
                client.stream("POST", self._url, content=content, headers=headers) as response,
            ):
                if response.status_code != 200:
                    raise ProviderError(
                        f"the model server refused the request (HTTP {response.status_code})."
                        f" Is a model named {self._model} loaded there?"
                    )
                received = bytearray()
                for chunk in response.iter_bytes():
                    received += chunk
                    if len(received) > MAX_REPLY_BYTES:
                        raise ProviderError("the model server's reply is too large")
                    if self._clock() - started > timeout:
                        raise ProviderError(f"the model ran past the {timeout:.0f} s time limit")
                return bytes(received)
        except httpx.ConnectError:
            raise ProviderError(
                f"no model server answers on port {self._port} of this computer"
            ) from None
        except httpx.TimeoutException:
            raise ProviderError(f"the model ran past the {timeout:.0f} s time limit") from None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as error:
            # Only its type: the message could quote the request.
            raise ProviderError(
                f"the request to the model server failed: {type(error).__name__}"
            ) from None


def _plain(message: Message) -> dict[str, Any]:
    """A message in the form these servers take, which has no documents and no tool plan."""
    if isinstance(message, ToolMessage):
        data = [item.document.data for item in message.content]
        return {
            "role": "tool",
            "tool_call_id": message.tool_call_id,
            "content": json.dumps(data[0] if len(data) == 1 else data, ensure_ascii=False),
        }
    if isinstance(message, AssistantMessage):
        text = "".join(part.text for part in message.content or []) or message.tool_plan or ""
        plain: dict[str, Any] = {"role": "assistant", "content": text}
        if message.tool_calls:
            plain["tool_calls"] = [call.model_dump() for call in message.tool_calls]
        return plain
    return message.model_dump()


def _message(said: _Said) -> AssistantMessage:
    text = said.content or ""
    for end in _THOUGHT_ENDS:
        text = text.rpartition(end)[2]
    if text.lstrip().startswith(_THOUGHT_STARTS):
        raise ModelOutputError("truncated", "the reply stopped while thinking", said.content or "")
    text = _WRAPPING.sub("", text).strip()
    if "<|" in text:
        raise ModelOutputError("bad_structure", "a control token in the answer", said.content or "")
    if not text and not said.tool_calls:
        raise ModelOutputError("empty_response", "the reply has no answer", said.content or "")
    prefix = f"call_{uuid4().hex[:12]}"  # our own ids, as for the other models
    calls = [
        ToolCall(
            id=f"{prefix}_{number}",
            function=FunctionCall(name=call.function.name, arguments=call.function.arguments),
        )
        for number, call in enumerate(said.tool_calls or [])
    ]
    if calls:
        return AssistantMessage(tool_plan=text or None, tool_calls=calls)
    return AssistantMessage(content=[TextContent(text=text)])


def _model_name(text: str) -> str:
    if MODEL_NAME.fullmatch(text) is None:
        raise argparse.ArgumentTypeError("letters, digits and . _ - @ : / only")
    return text


def _port(text: str) -> int:
    if not text.isascii() or not text.isdigit() or not 1 <= int(text[:6]) <= 65535:
        raise argparse.ArgumentTypeError("a number from 1 to 65535")
    return int(text)


def add_server_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--server-model",
        type=_model_name,
        metavar="NAME",
        help="use this model from a server on this computer, such as LM Studio, not Command R7B",
    )
    parser.add_argument(
        "--server-port",
        type=_port,
        default=DEFAULT_PORT,
        metavar="PORT",
        help=f"where that server listens on {HOST} (default {DEFAULT_PORT})",
    )


def chosen_model(args: argparse.Namespace) -> ModelProvider:
    """The model that `add_server_options` asked for, or the one Redoubt uses."""
    if args.server_model is not None:
        return LocalServerProvider(args.server_model, args.server_port)
    from redoubt.providers.mlx_local import MlxProvider  # slow to load, so only when it is used

    return MlxProvider()
