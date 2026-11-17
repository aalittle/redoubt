"""The MLX provider. A fake backend stands in for the model, so these run anywhere.

One smoke test at the end loads the real model; it skips where the weights are absent.
"""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from redoubt.messages import FunctionSpec, SystemMessage, ToolSpec, UserMessage
from redoubt.providers.base import ChatRequest, ModelOutputError, ProviderError
from redoubt.providers.mlx_local import DEFAULT_MODEL_DIR, MlxProvider, Step

ACTION = (
    '<|START_ACTION|>[{"tool_call_id": "0", "tool_name": "lookup", '
    '"parameters": {"q": "x"}}]<|END_ACTION|>'
)
TOOL = ToolSpec(
    function=FunctionSpec(
        name="lookup",
        description="Find a thing.",
        parameters={"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]},
    )
)


class FakeBackend:
    def __init__(self, pieces: list[str], fail: Exception | None = None) -> None:
        self.pieces = pieces
        self.fail = fail
        self.rendered: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
        self.generate_calls: list[dict[str, Any]] = []

    def render(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> str:
        self.rendered.append((messages, tools))
        return "PROMPT"

    def generate(
        self, prompt: str, *, max_tokens: int, temperature: float, seed: int | None
    ) -> Iterator[Step]:
        self.generate_calls.append(
            {"prompt": prompt, "max_tokens": max_tokens, "temperature": temperature, "seed": seed}
        )
        for count, piece in enumerate(self.pieces, start=1):
            if self.fail is not None:
                raise self.fail
            yield Step(piece, tokens_in=40, tokens_out=count)


class Clock:
    """Advances one second every time it is read."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 1.0
        return self.now


def provider_with(backend: FakeBackend, clock: Clock | None = None) -> MlxProvider:
    def factory(model_dir: Path) -> FakeBackend:
        return backend

    if clock is None:
        return MlxProvider(Path("/unused"), backend_factory=factory)
    return MlxProvider(Path("/unused"), backend_factory=factory, clock=clock)


def request(**overrides: Any) -> ChatRequest:
    fields: dict[str, Any] = {
        "messages": [SystemMessage(content="Be brief."), UserMessage(content="q")],
        "tools": [TOOL],
    }
    return ChatRequest(**(fields | overrides))


def test_renders_through_the_translator_and_parses_the_reply() -> None:
    backend = FakeBackend([ACTION[:20], ACTION[20:]])
    response = provider_with(backend).chat(request(temperature=0.0, seed=7, max_tokens=99))

    messages, tools = backend.rendered[0]
    assert [m["role"] for m in messages] == ["system", "user"]
    assert tools[0]["function"]["name"] == "lookup"
    assert backend.generate_calls == [
        {"prompt": "PROMPT", "max_tokens": 99, "temperature": 0.0, "seed": 7}
    ]
    assert response.raw == ACTION
    assert response.message.tool_calls is not None
    call = response.message.tool_calls[0]
    assert (call.function.name, json.loads(call.function.arguments)) == ("lookup", {"q": "x"})
    assert (response.usage.tokens_in, response.usage.tokens_out) == (40, 2)


def test_each_call_gets_fresh_call_ids() -> None:
    provider = provider_with(FakeBackend([ACTION]))
    first = provider.chat(request()).message.tool_calls
    second = provider.chat(request()).message.tool_calls
    assert first is not None and second is not None
    assert first[0].id != second[0].id


def test_model_loads_once_and_only_when_first_asked() -> None:
    loads: list[Path] = []
    backend = FakeBackend([ACTION])

    def factory(model_dir: Path) -> FakeBackend:
        loads.append(model_dir)
        return backend

    provider = MlxProvider(Path("/models/r7b"), backend_factory=factory)
    assert loads == []
    provider.chat(request())
    provider.chat(request())
    assert loads == [Path("/models/r7b")]


def test_unparseable_reply_is_a_model_output_error_with_the_raw_text() -> None:
    with pytest.raises(ModelOutputError) as caught:
        provider_with(FakeBackend(["Sure, the answer is 5."])).chat(request())
    assert caught.value.raw == "Sure, the answer is 5."


def test_stops_generating_when_the_time_limit_passes() -> None:
    backend = FakeBackend(["a"] * 100)
    with pytest.raises(ProviderError, match="time limit"):
        provider_with(backend, Clock()).chat(request(timeout_seconds=3))


def test_no_time_limit_lets_generation_finish() -> None:
    response = provider_with(FakeBackend([ACTION] + [""] * 50), Clock()).chat(request())
    assert response.raw == ACTION


def test_backend_failure_becomes_a_provider_error() -> None:
    backend = FakeBackend([ACTION], fail=MemoryError("metal"))
    with pytest.raises(ProviderError, match="MemoryError"):
        provider_with(backend).chat(request())


def test_a_conversation_the_template_cannot_render_is_a_provider_error() -> None:
    bad = request(messages=[UserMessage(content="q"), SystemMessage(content="late")])
    with pytest.raises(ProviderError, match="cannot render"):
        provider_with(FakeBackend([ACTION])).chat(bad)


def test_missing_model_names_the_folder(tmp_path: Path) -> None:
    pytest.importorskip("mlx_lm")
    with pytest.raises(ProviderError, match=r"~/.redoubt/models"):
        MlxProvider(tmp_path).chat(request())


@pytest.mark.skipif(
    not (DEFAULT_MODEL_DIR / "config.json").is_file(), reason="Command R7B weights not downloaded"
)
def test_real_model_returns_a_parsed_tool_call() -> None:
    spend = ToolSpec(
        function=FunctionSpec(
            name="ask_spending",
            description="Run one SQL SELECT against ask.transactions and return rows.",
            parameters={
                "type": "object",
                "properties": {"sql": {"type": "string"}},
                "required": ["sql"],
            },
        )
    )
    response = MlxProvider().chat(
        ChatRequest(
            messages=[
                SystemMessage(content="Answer spending questions with the ask_spending tool."),
                UserMessage(content="How much did I spend on groceries in Q3 2026?"),
            ],
            tools=[spend],
            temperature=0.0,
            max_tokens=300,
            timeout_seconds=120,
        )
    )
    assert response.message.tool_calls, response.raw
    assert response.message.tool_calls[0].function.name == "ask_spending"
    assert "select" in json.loads(response.message.tool_calls[0].function.arguments)["sql"].lower()
