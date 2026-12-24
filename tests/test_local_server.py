"""A model served by another program on this computer. No test connects to one."""

import argparse
import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import httpx
import pytest

from redoubt.messages import (
    AssistantMessage,
    Document,
    DocumentContent,
    FunctionCall,
    FunctionSpec,
    SystemMessage,
    ToolCall,
    ToolMessage,
    ToolSpec,
    UserMessage,
)
from redoubt.providers.base import ChatRequest, ModelOutputError, ProviderError
from redoubt.providers.local_server import (
    MAX_REPLY_BYTES,
    ROOM_TO_THINK,
    LocalServerProvider,
    add_server_options,
    chosen_model,
)
from redoubt.providers.mlx_local import MlxProvider

TOOL = ToolSpec(function=FunctionSpec(name="look", description="d", parameters={"type": "object"}))


def reply(content: str | None = "hello", **changes: Any) -> dict[str, Any]:
    said: dict[str, Any] = {"role": "assistant", "content": content}
    if "tool_calls" in changes:
        said["tool_calls"] = changes.pop("tool_calls")
    choice = {"index": 0, "message": said, "finish_reason": changes.pop("finish", "stop")}
    usage = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}
    return {"id": "x", "model": "mini", "choices": [choice], "usage": usage, **changes}


class Server:
    """Stands where the model server is. `sent` is everything it was given."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.sent: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        if isinstance(self.answer, httpx.Response):
            return self.answer
        return httpx.Response(200, json=self.answer)

    def provider(self, clock: Callable[[], float] = lambda: 0.0) -> LocalServerProvider:
        transport = httpx.MockTransport(self.handle)
        return LocalServerProvider("mini", 4321, transport=transport, clock=clock)

    def body(self) -> dict[str, Any]:
        return json.loads(self.sent[0].content)


def request(**changes: Any) -> ChatRequest:
    fields: dict[str, Any] = {"messages": [UserMessage(content="hi")], "tools": [], **changes}
    return ChatRequest(**fields)


def text_of(message: AssistantMessage) -> str:
    return "".join(part.text for part in message.content or [])


def test_it_asks_only_this_computer_and_reads_the_answer() -> None:
    server = Server(reply())
    provider = server.provider()
    answer = provider.chat(request(seed=7))
    assert text_of(answer.message) == "hello"
    assert (answer.usage.tokens_in, answer.usage.tokens_out) == (12, 3)
    assert str(server.sent[0].url) == "http://127.0.0.1:4321/v1/chat/completions"
    body = server.body()
    assert (body["model"], body["seed"], body["stream"]) == ("mini", 7, False)
    assert body["max_tokens"] == 1024 + ROOM_TO_THINK and "tools" not in body
    assert (provider.name, provider.route) == ("server:mini", "local")


def test_a_conversation_with_a_tool_is_put_in_the_servers_form() -> None:
    call = ToolCall(id="c1", function=FunctionCall(name="look", arguments="{}"))
    result = DocumentContent(document=Document(data={"store": "É"}))
    messages = [
        SystemMessage(content="s"),
        UserMessage(content="u"),
        AssistantMessage(tool_plan="I will look", tool_calls=[call]),
        ToolMessage(tool_call_id="c1", content=[result]),
    ]
    server = Server(reply())
    server.provider().chat(request(messages=messages, tools=[TOOL]))
    body = server.body()
    assert body["messages"] == [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {
            "role": "assistant",
            "content": "I will look",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "look", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": '{"store": "É"}'},
    ]
    assert body["tools"][0]["function"]["name"] == "look"


def test_a_tool_call_gets_an_id_of_our_own() -> None:
    calls = [{"id": "theirs", "type": "function", "function": {"name": "look", "arguments": "{}"}}]
    message = Server(reply(None, tool_calls=calls)).provider().chat(request(tools=[TOOL])).message
    assert message.tool_calls is not None and message.content is None
    assert message.tool_calls[0].function.name == "look"
    assert message.tool_calls[0].id.startswith("call_")


@pytest.mark.parametrize(
    "content",
    [
        "<|START_THINKING|>hm, 1: Rent?<|END_THINKING|><|START_TEXT|>1: Gas<|END_TEXT|>",
        "hm<|END_THINKING|><|START_RESPONSE|>1: Gas<|END_RESPONSE|><|END_OF_TURN_TOKEN|>",
        "<think>1: Rent</think>\n1: Gas\n",
    ],
)
def test_what_the_model_thought_is_not_part_of_the_answer(content: str) -> None:
    assert text_of(Server(reply(content)).provider().chat(request()).message) == "1: Gas"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (reply("half", finish="length"), "truncated"),
        (reply("<think>still going"), "truncated"),
        (reply("1: Gas <|START_ACTION|>"), "bad_structure"),
        (reply(""), "empty_response"),
        (reply(None), "empty_response"),
    ],
)
def test_an_answer_that_cannot_be_used(answer: dict[str, Any], reason: str) -> None:
    with pytest.raises(ModelOutputError) as caught:
        Server(answer).provider().chat(request())
    assert caught.value.reason == reason
    assert caught.value.usage is not None and caught.value.usage.tokens_out == 3


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (httpx.ConnectError("SECRET"), "no model server answers on port 4321"),
        (httpx.ReadTimeout("SECRET"), "past the 60 s time limit"),
        (httpx.ReadError("SECRET"), "failed: ReadError"),
        (httpx.Response(404, text="SECRET"), "HTTP 404.*Is a model named mini loaded"),
        (httpx.Response(302, headers={"location": "https://evil.example/"}), "HTTP 302"),
        (httpx.Response(200, text="SECRET"), "not in the expected form"),
        (httpx.Response(200, content=b" " * (MAX_REPLY_BYTES + 1)), "too large"),
        (reply(usage={"prompt_tokens": -1, "completion_tokens": 0}), "not in the expected form"),
        (reply(choices=[]), "not in the expected form"),
        (reply(model="other\x1b[2J"), "asked for the model mini, and other"),
    ],
)
def test_a_server_that_fails_is_one_plain_line(answer: Any, says: str) -> None:
    server = Server(answer)
    with pytest.raises(ProviderError, match=says) as caught:
        server.provider().chat(request())
    assert "SECRET" not in str(caught.value) and "\x1b" not in str(caught.value)
    assert len(server.sent) == 1  # no retry, and no redirect followed


def test_it_keeps_to_the_time_the_run_has_left() -> None:
    server = Server(reply())
    with pytest.raises(ProviderError, match="no time left"):
        server.provider().chat(request(timeout_seconds=0.0))
    assert not server.sent
    ticks = iter([0.0, 6.0, 6.0])
    with pytest.raises(ProviderError, match="past the 5 s time limit"):
        server.provider(clock=lambda: next(ticks)).chat(request(timeout_seconds=5.0))


def test_it_works_over_a_real_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            answer = json.dumps(reply(f"{self.path} {asked['messages'][0]['content']}")).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    monkeypatch.setenv("HTTP_PROXY", "http://192.0.2.1:9")  # must have no say
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.timeout = 5  # so that a request that never comes doesn't hold up the suite
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        provider = LocalServerProvider("mini", server.server_address[1])
        answer = provider.chat(request(timeout_seconds=10.0))
        thread.join(10)
    assert text_of(answer.message) == "/v1/chat/completions hi"


def test_the_options_choose_a_model_and_a_port_but_no_address() -> None:
    parser = argparse.ArgumentParser()
    add_server_options(parser)
    assert isinstance(chosen_model(parser.parse_args([])), MlxProvider)
    chosen = chosen_model(parser.parse_args(["--server-model", "north-mini"]))
    assert chosen.name == "server:north-mini"
    for bad in (
        ["--server-model", "a b"],
        ["--server-model", ""],
        ["--server-port", "0"],
        ["--server-port", "65536"],
        ["--server-port", "80@evil.example"],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(bad)
