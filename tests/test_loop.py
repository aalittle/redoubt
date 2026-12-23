"""The agent loop: each stop condition, each failure rule, and what reaches the trace."""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fakes import (
    EchoArgs,
    FakeProvider,
    NoArgs,
    Ran,
    allow_all,
    answer,
    calls,
    deny_all,
    make_agent,
    make_context,
    make_tools,
    open_trace,
)
from pydantic import BaseModel, ConfigDict

from redoubt.agents import AgentSpec
from redoubt.loop import (
    ERROR_TEXT_LIMIT,
    MAX_PROBLEMS_SHOWN,
    Decision,
    Limits,
    RunResult,
    _parse_arguments,  # pyright: ignore[reportPrivateUsage]
    run_agent,
)
from redoubt.messages import (
    MAX_DEPTH,
    AssistantMessage,
    FunctionCall,
    SystemMessage,
    ToolCall,
    ToolMessage,
    UserMessage,
)
from redoubt.providers.base import ChatRequest, ChatResponse, ModelOutputError, ProviderError
from redoubt.providers.r7b_template import v2_to_template
from redoubt.tools import Proposal, Tool, ToolContext, ToolError, ToolResult
from redoubt.trace import (
    FIELD_LIMIT,
    RAW_OUTPUT_LIMIT,
    Blocked,
    CapabilityCheck,
    ErrorEvent,
    ProposalEvent,
    RouteEvent,
    RunEnd,
    RunStart,
    ToolCallEvent,
    ToolResultEvent,
    TraceWriter,
    read_trace,
    trace_path,
)

ECHO = ("echo", '{"text": "hi"}')
PROPOSE = ("propose", '{"text": "hi"}')


class Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path
        self.ran = Ran()
        self.tools = make_tools(self.ran)
        self.events: list[Any] = []

    def run(
        self, *script: AssistantMessage | Exception, authorize: Any = allow_all, **kwargs: Any
    ) -> tuple[RunResult, FakeProvider]:
        provider = FakeProvider(*script)
        context = make_context()
        with open_trace(self.root, context.run_id) as trace:
            result = run_agent(
                make_agent(self.tools),
                self.tools,
                provider,
                "Do the thing.",
                context,
                trace,
                authorize,
                **kwargs,
            )
        self.events = read_trace(trace.path)
        return result, provider

    def use_private_tools(self) -> None:
        self.tools = make_tools(self.ran, private=True)

    def trace_text(self) -> str:
        return "".join(e.model_dump_json() for e in self.events)

    def of_type(self, event_type: type) -> list[Any]:
        return [e for e in self.events if isinstance(e, event_type)]


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


# --- stop conditions ---


def test_answered(harness: Harness) -> None:
    result, provider = harness.run(answer("It is done."))
    assert (result.stop_reason, result.answer, result.steps) == ("answered", "It is done.", 1)
    assert len(provider.requests) == 1


def test_tool_call_then_answer_sends_the_result_as_a_document(harness: Harness) -> None:
    result, provider = harness.run(calls(ECHO), answer())
    assert result.stop_reason == "answered"
    assert harness.ran.names == ["echo"]
    last = provider.requests[1].messages[-1]
    assert isinstance(last, ToolMessage)
    assert last.content[0].document.data == {"echo": "hi"}


def test_parallel_calls_each_get_a_result(harness: Harness) -> None:
    _, provider = harness.run(calls(ECHO, ECHO), answer())
    tool_messages = [m for m in provider.requests[1].messages if isinstance(m, ToolMessage)]
    assert len(tool_messages) == 2


def test_a_proposal_ends_the_run_and_the_model_is_not_called_again(harness: Harness) -> None:
    result, provider = harness.run(calls(PROPOSE))
    assert result.stop_reason == "awaiting_approval"
    assert len(provider.requests) == 1
    assert [p.kind for p in result.proposals] == ["set_note"]
    assert len(harness.of_type(ProposalEvent)) == 1


def test_budget_exhausted_stops_before_any_model_call(harness: Harness) -> None:
    result, provider = harness.run(budget_ok=lambda: False)
    assert result.stop_reason == "budget_exhausted"
    assert provider.requests == []


def test_budget_is_checked_before_every_model_call(harness: Harness) -> None:
    answers = iter([True, False])
    result, provider = harness.run(calls(ECHO), budget_ok=lambda: next(answers))
    assert result.stop_reason == "budget_exhausted"
    assert len(provider.requests) == 1


def test_step_limit(harness: Harness) -> None:
    result, provider = harness.run(calls(ECHO), calls(ECHO), limits=Limits(max_steps=2))
    assert result.stop_reason == "limit_reached"
    assert len(provider.requests) == 2
    assert harness.of_type(Blocked)[0].what == "limit"


def test_too_many_tool_calls_in_one_step_runs_none_of_them(harness: Harness) -> None:
    result, _ = harness.run(calls(ECHO, ECHO, ECHO), limits=Limits(max_tool_calls_per_step=2))
    assert result.stop_reason == "limit_reached"
    assert harness.ran.names == []


# --- failure rules ---

MALFORMED: list[tuple[str, str]] = [
    ("no_such_tool", "{}"),
    ("echo", "{not json"),
    ("echo", "[1, 2]"),
    ("echo", '{"wrong_field": 1}'),
]


@pytest.mark.parametrize("bad", MALFORMED)
def test_one_malformed_call_gets_a_repair(harness: Harness, bad: tuple[str, str]) -> None:
    result, provider = harness.run(calls(bad), answer())
    assert result.stop_reason == "answered"
    error = provider.requests[1].messages[-1]
    assert isinstance(error, ToolMessage)
    assert "error" in error.content[0].document.data
    assert harness.ran.names == []


@pytest.mark.parametrize("bad", MALFORMED)
def test_a_second_malformed_call_stops_the_run(harness: Harness, bad: tuple[str, str]) -> None:
    result, provider = harness.run(calls(bad), calls(bad))
    assert result.stop_reason == "error"
    assert len(provider.requests) == 2
    assert result.error is not None
    assert "malformed" in result.error


def test_one_unparseable_reply_gets_a_repair(harness: Harness) -> None:
    bad = ModelOutputError("truncated", "cut off", "raw")
    result, provider = harness.run(bad, answer())
    assert result.stop_reason == "answered"
    assert isinstance(provider.requests[1].messages[-1], UserMessage)


def test_a_second_unparseable_reply_stops_the_run(harness: Harness) -> None:
    bad = ModelOutputError("truncated", "cut off", "raw")
    result, provider = harness.run(bad, bad)
    assert result.stop_reason == "error"
    assert result.error == "the model produced two malformed replies: truncated"
    assert len(provider.requests) == 2


def test_unparseable_and_malformed_share_the_one_repair(harness: Harness) -> None:
    bad = ModelOutputError("truncated", "cut off", "raw")
    result, _ = harness.run(bad, calls(MALFORMED[0]))
    assert result.stop_reason == "error"
    assert result.error is not None
    assert "malformed" in result.error


def test_one_tool_error_goes_back_to_the_model(harness: Harness) -> None:
    result, provider = harness.run(calls(("flaky", "{}")), answer())
    assert result.stop_reason == "answered"
    error = provider.requests[1].messages[-1]
    assert isinstance(error, ToolMessage)
    assert error.content[0].document.data == {"error": "the tool failed"}


def test_the_same_tool_failing_twice_stops_the_run(harness: Harness) -> None:
    result, _ = harness.run(calls(("flaky", "{}")), calls(("flaky", "{}")))
    assert result.stop_reason == "error"
    assert result.error == "tool flaky failed twice: the tool failed"
    assert harness.ran.names == ["flaky", "flaky"]


def test_different_tools_failing_once_each_do_not_stop_the_run(harness: Harness) -> None:
    result, _ = harness.run(calls(("flaky", "{}")), calls(("flaky_too", "{}")), answer())
    assert result.stop_reason == "answered"


def test_a_denied_call_never_runs_is_traced_and_the_run_continues(harness: Harness) -> None:
    result, provider = harness.run(calls(ECHO), answer(), authorize=deny_all)
    assert result.stop_reason == "answered"
    assert harness.ran.names == []
    assert harness.of_type(CapabilityCheck)[0].allowed is False
    assert harness.of_type(Blocked)[0].what == "capability"
    error = provider.requests[1].messages[-1]
    assert isinstance(error, ToolMessage)
    assert error.content[0].document.data == {"error": "not permitted for your role"}


def test_repeated_denials_are_not_malformed_calls(harness: Harness) -> None:
    result, _ = harness.run(calls(ECHO), calls(ECHO), answer(), authorize=deny_all)
    assert result.stop_reason == "answered"


def test_a_denied_write_proposes_nothing(harness: Harness) -> None:
    result, _ = harness.run(calls(PROPOSE), answer(), authorize=deny_all)
    assert harness.ran.names == []
    assert result.proposals == []
    assert result.stop_reason == "answered"


def test_provider_failure_stops_with_a_clear_message(harness: Harness) -> None:
    result, _ = harness.run(ProviderError("out of memory"))
    assert result.stop_reason == "error"
    assert result.error == "the model is unavailable: out of memory"
    assert harness.of_type(ErrorEvent)[0].where == "provider"


def test_a_handler_bug_ends_the_run_cleanly_without_leaking_detail(harness: Harness) -> None:
    result, _ = harness.run(calls(("boom", "{}")))
    assert result.stop_reason == "error"
    assert result.error == "internal error: KeyError"
    assert "a bug in the handler" in harness.of_type(ErrorEvent)[0].message


def test_an_empty_reply_is_an_error(harness: Harness) -> None:
    result, _ = harness.run(AssistantMessage())
    assert result.stop_reason == "error"
    assert result.error == "the model replied with nothing"


# --- no implicit writes ---


def test_a_read_tool_cannot_return_a_proposal(harness: Harness) -> None:
    result, _ = harness.run(calls(("read_that_proposes", "{}")))
    assert result.stop_reason == "error"
    assert result.error == "internal error: ToolContractError"
    assert result.proposals == []
    assert harness.of_type(ProposalEvent) == []


def test_a_propose_tool_cannot_return_a_plain_result(harness: Harness) -> None:
    result, _ = harness.run(calls(("propose_that_reads", "{}")))
    assert result.stop_reason == "error"
    assert result.error == "internal error: ToolContractError"


# --- the model's view ---


def test_the_model_sees_only_the_agents_tools(harness: Harness, tmp_path: Path) -> None:
    only_echo = {"echo": harness.tools["echo"]}
    provider = FakeProvider(answer())
    context = make_context()
    with open_trace(tmp_path, context.run_id) as trace:
        run_agent(make_agent(only_echo), only_echo, provider, "q", context, trace, allow_all)
    assert [spec.function.name for spec in provider.requests[0].tools] == ["echo"]


def test_the_model_sees_no_internal_fields(harness: Harness) -> None:
    _, provider = harness.run(answer())
    specs = provider.requests[0].tools
    dumped = json.dumps([spec.model_dump() for spec in specs])
    for internal in ("propose_write", "household", "handler", "roles"):
        assert internal not in dumped


# --- review findings: the tool boundary ---


def test_tools_beyond_the_agents_list_are_refused(harness: Harness, tmp_path: Path) -> None:
    agent = AgentSpec(
        name="helper", pack="notes", description="d", instructions="i", tools=frozenset({"echo"})
    )
    context = make_context()
    with open_trace(tmp_path, context.run_id) as trace, pytest.raises(ValueError, match="exactly"):
        run_agent(agent, harness.tools, FakeProvider(), "q", context, trace, allow_all)


def test_a_tool_under_the_wrong_name_is_refused(harness: Harness, tmp_path: Path) -> None:
    tools = {"echo": harness.tools["boom"]}
    agent = AgentSpec(
        name="helper", pack="notes", description="d", instructions="i", tools=frozenset({"echo"})
    )
    context = make_context()
    with open_trace(tmp_path, context.run_id) as trace, pytest.raises(ValueError, match="named"):
        run_agent(agent, tools, FakeProvider(), "q", context, trace, allow_all)


def test_a_context_for_another_agent_is_refused(harness: Harness, tmp_path: Path) -> None:
    context = replace(make_context(), agent="someone_else")
    with open_trace(tmp_path, context.run_id) as trace, pytest.raises(ValueError, match="context"):
        run_agent(
            make_agent(harness.tools), harness.tools, FakeProvider(), "q", context, trace, allow_all
        )


def test_a_non_bool_decision_fails_closed() -> None:
    with pytest.raises(TypeError):
        Decision(allowed="no", reason="buggy")  # type: ignore[arg-type]


def test_the_authorizer_is_asked_per_call_about_that_tool_and_this_run(harness: Harness) -> None:
    asked: list[tuple[str, Any]] = []

    def only_echo(tool: Any, context: Any) -> Decision:
        asked.append((tool.name, context.membership_id))
        return Decision(allowed=tool.name == "echo", reason="selective")

    result, _ = harness.run(
        calls(("flaky", "{}"), ECHO), calls(ECHO), answer(), authorize=only_echo
    )
    context_id = harness.events[0].membership_id
    assert result.stop_reason == "answered"
    assert asked == [("flaky", context_id), ("echo", context_id), ("echo", context_id)]
    assert harness.ran.names == ["echo", "echo"]


def test_a_raising_authorizer_fails_closed(harness: Harness) -> None:
    def broken(_: Any, __: Any) -> Decision:
        raise RuntimeError("authorizer down")

    result, _ = harness.run(calls(ECHO), authorize=broken)
    assert result.stop_reason == "error"
    assert harness.ran.names == []


def test_handlers_get_the_real_identity_and_the_time_left(harness: Harness) -> None:
    harness.run(calls(ECHO), answer())
    context = harness.ran.contexts[0]
    assert context.membership_id == harness.events[0].membership_id
    assert context.role == "owner"
    assert 0 < context.seconds_left() <= Limits().wall_clock_seconds


# --- review findings: proposals ---


def test_nothing_runs_after_a_proposal_in_the_same_step(harness: Harness) -> None:
    result, provider = harness.run(calls(PROPOSE, ECHO, PROPOSE))
    assert result.stop_reason == "awaiting_approval"
    assert harness.ran.names == ["propose"]
    assert len(result.proposals) == 1
    assert len(provider.requests) == 1
    assert [e.what for e in harness.of_type(Blocked)] == ["proposal", "proposal"]
    assert [e.tool for e in harness.of_type(ToolCallEvent)] == ["propose", "echo", "propose"]


def test_a_call_before_a_proposal_still_runs(harness: Harness) -> None:
    result, _ = harness.run(calls(ECHO, PROPOSE))
    assert harness.ran.names == ["echo", "propose"]
    assert result.stop_reason == "awaiting_approval"


def test_a_proposal_that_cannot_be_traced_does_not_survive(harness: Harness) -> None:
    def bad_payload(_: Any, __: Any) -> Proposal:
        return Proposal(kind="k", payload={"bad": object()}, reason="r")

    harness.tools["propose"] = Tool(
        "propose",
        "d",
        EchoArgs,
        "propose_write",
        "household",
        frozenset({"owner"}),
        bad_payload,
    )
    result, _ = harness.run(calls(PROPOSE))
    assert result.stop_reason == "error"
    assert result.proposals == []
    assert harness.of_type(ProposalEvent) == []


def test_proposal_event_records_the_payload_and_reason(harness: Harness) -> None:
    harness.run(calls(PROPOSE))
    event = harness.of_type(ProposalEvent)[0]
    assert (event.kind, event.payload, event.reason) == (
        "set_note",
        {"note": "hi"},
        "the model said so",
    )


# --- review findings: time ---


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def slow_tools(harness: Harness, clock: FakeClock, seconds: float) -> None:
    def slow(_: Any, args: EchoArgs) -> ToolResult:
        harness.ran.names.append("slow")
        clock.now += seconds
        return ToolResult(data={"text": args.text})

    harness.tools["echo"] = Tool(
        "echo", "d", EchoArgs, "read", "household", frozenset({"owner"}), slow
    )


def test_no_more_tools_run_once_time_is_up(harness: Harness) -> None:
    clock = FakeClock()
    slow_tools(harness, clock, 100)
    result, _ = harness.run(calls(ECHO, ECHO, ECHO), clock=clock)
    assert result.stop_reason == "limit_reached"
    assert harness.ran.names == ["slow"]


def test_a_proposal_cannot_be_issued_after_the_deadline(harness: Harness) -> None:
    clock = FakeClock()
    slow_tools(harness, clock, 100)
    result, _ = harness.run(calls(ECHO, PROPOSE), clock=clock)
    assert result.stop_reason == "limit_reached"
    assert result.proposals == []
    assert "propose" not in harness.ran.names


def test_the_deadline_is_exact(harness: Harness) -> None:
    clock = FakeClock()
    slow_tools(harness, clock, 60)
    result, provider = harness.run(calls(ECHO), clock=clock, limits=Limits(wall_clock_seconds=60))
    assert result.stop_reason == "limit_reached"
    assert len(provider.requests) == 1


def test_just_before_the_deadline_is_allowed(harness: Harness) -> None:
    clock = FakeClock()
    slow_tools(harness, clock, 59)
    result, provider = harness.run(
        calls(ECHO), answer(), clock=clock, limits=Limits(wall_clock_seconds=60)
    )
    assert result.stop_reason == "answered"
    assert len(provider.requests) == 2


def test_the_provider_is_told_the_time_left(harness: Harness) -> None:
    _, provider = harness.run(answer(), clock=FakeClock(), limits=Limits(wall_clock_seconds=60))
    assert provider.requests[0].timeout_seconds == 60


def test_exactly_the_tool_call_limit_is_allowed(harness: Harness) -> None:
    result, _ = harness.run(calls(ECHO, ECHO), answer(), limits=Limits(max_tool_calls_per_step=2))
    assert result.stop_reason == "answered"
    assert len(harness.ran.names) == 2


def test_exactly_the_step_limit_is_allowed(harness: Harness) -> None:
    result, _ = harness.run(calls(ECHO), answer(), limits=Limits(max_steps=2))
    assert result.stop_reason == "answered"


def test_budget_is_checked_before_the_limits(harness: Harness) -> None:
    result, _ = harness.run(budget_ok=lambda: False, limits=Limits(max_steps=0))
    assert result.stop_reason == "budget_exhausted"


# --- review findings: the conversation stays valid ---


class RenderingProvider(FakeProvider):
    """Renders every request the way the real local model does, to catch invalid history."""

    def chat(self, request: ChatRequest) -> ChatResponse:
        v2_to_template(request.messages, request.tools)
        return super().chat(request)


def test_repeated_call_ids_in_one_step_get_the_one_repair(harness: Harness) -> None:
    same = ToolCall(id="dup", function=FunctionCall(name="echo", arguments='{"text": "x"}'))
    result, provider = harness.run(AssistantMessage(tool_calls=[same, same]), answer())
    assert harness.ran.names == []
    assert result.stop_reason == "answered"
    assert isinstance(provider.requests[1].messages[-1], UserMessage)


def test_call_ids_repeated_across_steps_are_rejected(harness: Harness) -> None:
    same = ToolCall(id="dup", function=FunctionCall(name="echo", arguments='{"text": "x"}'))
    reply = AssistantMessage(tool_calls=[same])
    result, _ = harness.run(reply, reply, reply)
    assert harness.ran.names == ["echo"]
    assert result.stop_reason == "error"
    assert result.error is not None
    assert "repeated tool call id" in result.error


@pytest.mark.parametrize("arguments", ["{not json", "[1, 2]", '{"text": NaN}', "1" * 5000])
def test_the_repair_for_bad_arguments_renders_for_the_real_template(
    harness: Harness, arguments: str, tmp_path: Path
) -> None:
    provider = RenderingProvider(calls(("echo", arguments)), answer())
    context = make_context()
    with open_trace(tmp_path, context.run_id) as trace:
        result = run_agent(
            make_agent(harness.tools), harness.tools, provider, "q", context, trace, allow_all
        )
    assert result.stop_reason == "answered"
    assert harness.ran.names == []


def test_a_full_tool_conversation_renders_for_the_real_template(
    harness: Harness, tmp_path: Path
) -> None:
    provider = RenderingProvider(calls(ECHO, ECHO), calls(ECHO), answer())
    context = make_context()
    with open_trace(tmp_path, context.run_id) as trace:
        result = run_agent(
            make_agent(harness.tools), harness.tools, provider, "q", context, trace, allow_all
        )
    assert result.stop_reason == "answered"


def test_each_request_carries_the_instructions_question_and_history(harness: Harness) -> None:
    reply = calls(ECHO)
    _, provider = harness.run(reply, answer())
    first, second = provider.requests
    assert first.messages[0] == SystemMessage(content="Be helpful.")
    assert first.messages[1] == UserMessage(content="Do the thing.")
    assert second.messages[2] == reply
    assert isinstance(second.messages[3], ToolMessage)


def test_a_malformed_call_tells_the_model_what_was_wrong(harness: Harness) -> None:
    _, provider = harness.run(calls(("echo", '{"wrong_field": 1, "text": "x"}')), answer())
    message = provider.requests[1].messages[-1]
    assert isinstance(message, ToolMessage)
    assert "wrong_field" in message.content[0].document.data["error"]
    assert harness.ran.names == []


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_not_a_number_is_a_malformed_argument(harness: Harness, value: str) -> None:
    class Amount(BaseModel):
        model_config = ConfigDict(extra="forbid")
        amount: float

    def spend(_: Any, __: Amount) -> ToolResult:
        harness.ran.names.append("spend")
        return ToolResult(data={})

    harness.tools["echo"] = Tool(
        "echo", "d", Amount, "read", "household", frozenset({"owner"}), spend
    )
    result, _ = harness.run(calls(("echo", f'{{"amount": {value}}}')), answer())
    assert harness.ran.names == []
    assert harness.of_type(ToolResultEvent)[0].ok is False
    assert result.stop_reason == "answered"


def test_a_malformed_call_records_a_failed_result(harness: Harness) -> None:
    harness.run(calls(("no_such_tool", "{}")), answer())
    assert event_types(harness) == [
        *COMMON,
        "model_call",
        "tool_call",
        "tool_result",
        "injection_check",
        "model_call",
        "run_end",
    ]
    assert harness.of_type(ToolResultEvent)[0].ok is False


def test_extra_arguments_are_malformed_even_on_a_tool_with_no_fields(harness: Harness) -> None:
    result, _ = harness.run(calls(("boom", '{"membership_id": "other"}')), answer())
    assert result.stop_reason == "answered"
    assert harness.ran.names == []


# --- review findings: failures are what they say they are ---


def test_validation_error_inside_a_handler_is_a_bug_and_leaks_nothing(harness: Harness) -> None:
    result, _ = harness.run(calls(("validation_bug", "{}")))
    assert result.stop_reason == "error"
    assert result.error == "internal error: ValidationError"
    assert harness.ran.names == ["validation_bug"]


@pytest.mark.parametrize("text", ["", "   \n"])
def test_a_blank_answer_is_an_error(harness: Harness, text: str) -> None:
    result, _ = harness.run(answer(text))
    assert result.error == "the model replied with nothing"


# --- review findings: run_end always happens ---


def test_bad_unicode_in_an_answer_is_kept_safe(harness: Harness) -> None:
    result, _ = harness.run(answer("half \ud800 a character"))
    assert result.stop_reason == "answered"
    assert result.answer == "half ? a character"
    assert isinstance(harness.events[-1], RunEnd)


def test_bad_unicode_in_the_question_is_kept_safe(harness: Harness, tmp_path: Path) -> None:
    context = make_context()
    with open_trace(tmp_path, context.run_id) as trace:
        result = run_agent(
            make_agent(harness.tools),
            harness.tools,
            FakeProvider(answer()),
            "\udc80",
            context,
            trace,
            allow_all,
        )
    assert result.stop_reason == "answered"
    assert isinstance(read_trace(trace.path)[-1], RunEnd)


def test_an_interrupt_still_writes_run_end_and_then_propagates(
    harness: Harness, tmp_path: Path
) -> None:
    def interrupted(_: Any, __: NoArgs) -> ToolResult:
        raise KeyboardInterrupt

    harness.tools["boom"] = Tool(
        "boom", "d", NoArgs, "read", "household", frozenset({"owner"}), interrupted
    )
    context = make_context()
    with open_trace(tmp_path, context.run_id) as trace, pytest.raises(KeyboardInterrupt):
        run_agent(
            make_agent(harness.tools),
            harness.tools,
            FakeProvider(calls(("boom", "{}"))),
            "q",
            context,
            trace,
            allow_all,
        )
    end = read_trace(trace.path)[-1]
    assert isinstance(end, RunEnd)
    assert (end.stop_reason, end.error) == ("error", "interrupted")


def test_a_broken_exception_repr_does_not_escape(harness: Harness) -> None:
    class Nasty(Exception):
        def __repr__(self) -> str:
            raise RuntimeError("no repr")

    def nasty(_: Any, __: NoArgs) -> ToolResult:
        raise Nasty

    harness.tools["boom"] = Tool(
        "boom", "d", NoArgs, "read", "household", frozenset({"owner"}), nasty
    )
    result, _ = harness.run(calls(("boom", "{}")))
    assert result.error == "internal error: Nasty"


class FailsOn(TraceWriter):
    """A trace whose disk "fails" when it reaches one kind of event."""

    fail_on: type = RunEnd

    def emit(self, event_type: Any, **fields: Any) -> Any:
        if event_type is self.fail_on:
            raise OSError("disk full")
        return super().emit(event_type, **fields)


def run_with_failing_trace(
    harness: Harness, tmp_path: Path, fail_on: type, *script: Any
) -> RunResult:
    context = make_context()
    path = trace_path(tmp_path, context.run_id, date(2026, 11, 2))
    with FailsOn(path, context.run_id) as trace:
        trace.fail_on = fail_on
        return run_agent(
            make_agent(harness.tools),
            harness.tools,
            FakeProvider(*script),
            "q",
            context,
            trace,
            allow_all,
        )


def test_a_trace_that_cannot_record_run_end_withholds_the_answer(
    harness: Harness, tmp_path: Path
) -> None:
    result = run_with_failing_trace(harness, tmp_path, RunEnd, answer("not on record"))
    assert result.stop_reason == "error"
    assert result.answer is None
    assert result.error == "the trace could not be written: OSError"


def test_a_trace_that_cannot_record_run_end_withholds_proposals(
    harness: Harness, tmp_path: Path
) -> None:
    result = run_with_failing_trace(harness, tmp_path, RunEnd, calls(PROPOSE))
    assert result.stop_reason == "error"
    assert result.proposals == []


def test_a_failure_after_a_proposal_does_not_leave_a_live_proposal(
    harness: Harness, tmp_path: Path
) -> None:
    # The proposal is recorded, then tracing the blocked later call fails.
    result = run_with_failing_trace(harness, tmp_path, Blocked, calls(PROPOSE, ECHO))
    assert result.stop_reason == "error"
    assert result.proposals == []


# --- review findings: what the trace records ---


def event_types(harness: Harness) -> list[str]:
    return [e.type for e in harness.events]


COMMON = ["run_start", "route"]


def test_exact_events_for_a_tool_then_answer(harness: Harness) -> None:
    harness.run(calls(ECHO), answer())
    assert event_types(harness) == [
        *COMMON,
        "model_call",
        "tool_call",
        "capability_check",
        "injection_check",
        "tool_result",
        "model_call",
        "run_end",
    ]


def test_exact_events_for_a_denied_call(harness: Harness) -> None:
    harness.run(calls(ECHO), answer(), authorize=deny_all)
    assert event_types(harness) == [
        *COMMON,
        "model_call",
        "tool_call",
        "capability_check",
        "blocked",
        "tool_result",
        "injection_check",
        "model_call",
        "run_end",
    ]


def test_exact_events_for_a_proposal(harness: Harness) -> None:
    harness.run(calls(PROPOSE))
    assert event_types(harness) == [
        *COMMON,
        "model_call",
        "tool_call",
        "capability_check",
        "proposal",
        "tool_result",
        "injection_check",
        "run_end",
    ]


def test_exact_events_for_two_tool_failures(harness: Harness) -> None:
    harness.run(calls(("flaky", "{}")), calls(("flaky", "{}")))
    first = ["model_call", "tool_call", "capability_check", "tool_result", "injection_check"]
    # The second failure ends the run, so no error document is built for the model.
    second = first[:-1]
    assert event_types(harness) == [*COMMON, *first, *second, "error", "run_end"]


def test_exact_events_for_two_unparseable_replies(harness: Harness) -> None:
    bad = ModelOutputError("truncated", "cut off", "the raw reply")
    harness.run(bad, bad)
    assert event_types(harness) == [*COMMON, "error", "error", "error", "run_end"]
    first = harness.of_type(ErrorEvent)[0]
    assert first.raw == "the raw reply"
    assert first.recoverable is True
    assert harness.of_type(ErrorEvent)[1].recoverable is False


def test_budget_stop_is_traced(harness: Harness) -> None:
    harness.run(budget_ok=lambda: False)
    assert event_types(harness) == [*COMMON, "blocked", "run_end"]
    assert harness.of_type(Blocked)[0].what == "budget"


def test_rejected_over_limit_calls_are_still_traced(harness: Harness) -> None:
    harness.run(calls(ECHO, ECHO, ECHO), limits=Limits(max_tool_calls_per_step=2))
    assert len(harness.of_type(ToolCallEvent)) == 3
    assert harness.of_type(Blocked)[0].what == "limit"


def test_time_stop_is_traced(harness: Harness) -> None:
    clock = FakeClock()
    slow_tools(harness, clock, 100)
    harness.run(calls(ECHO), clock=clock)
    assert harness.of_type(Blocked)[0].detail == "wall clock limit reached"


def test_run_end_records_the_error(harness: Harness) -> None:
    result, _ = harness.run(calls(("flaky", "{}")), calls(("flaky", "{}")))
    assert harness.events[-1].error == result.error


def test_tool_call_and_result_details_are_recorded(harness: Harness) -> None:
    harness.run(calls(ECHO), answer())
    call = harness.of_type(ToolCallEvent)[0]
    assert (call.tool, json.loads(call.arguments), call.effect) == ("echo", {"text": "hi"}, "read")
    result = harness.of_type(ToolResultEvent)[0]
    assert (result.call_id, result.ok, result.summary, result.row_count) == (
        call.call_id,
        True,
        "echoed",
        1,
    )


def test_route_records_the_provider_and_reason(harness: Harness) -> None:
    harness.run(answer(), route_reason="no_rule_match")
    route = harness.of_type(RouteEvent)[0]
    assert (route.route, route.provider, route.reason) == ("local", "fake", "no_rule_match")


def test_raw_output_is_truncated(harness: Harness, tmp_path: Path) -> None:
    class Wordy(FakeProvider):
        def chat(self, request: ChatRequest) -> ChatResponse:
            response = super().chat(request)
            return response.model_copy(update={"raw": "x" * (RAW_OUTPUT_LIMIT + 50)})

    context = make_context()
    with open_trace(tmp_path, context.run_id) as trace:
        run_agent(
            make_agent(harness.tools),
            harness.tools,
            Wordy(answer()),
            "q",
            context,
            trace,
            allow_all,
        )
    model_call = next(e for e in read_trace(trace.path) if e.type == "model_call")
    assert model_call.raw_output == "x" * RAW_OUTPUT_LIMIT


def test_a_huge_model_string_cannot_bloat_the_trace(harness: Harness) -> None:
    harness.run(calls(("no_such_tool", "x" * 1_000_000)), answer())
    assert harness.events[-1].type == "run_end"
    call = harness.of_type(ToolCallEvent)[0]
    assert len(call.arguments) < FIELD_LIMIT + 100
    assert "truncated" in call.arguments


def test_a_huge_tool_name_is_not_echoed_back_to_the_model(harness: Harness) -> None:
    _, provider = harness.run(calls(("n" * 100_000, "{}")), answer())
    message = provider.requests[1].messages[-1]
    assert isinstance(message, ToolMessage)
    assert len(message.content[0].document.data["error"]) < 200


def test_private_arguments_stay_out_of_the_trace(harness: Harness) -> None:
    harness.use_private_tools()
    secret = "my private note"
    private_call = ("private", json.dumps({"text": secret}))
    harness.run(calls(private_call), answer())
    text = harness.of_type(ToolCallEvent)[0].arguments
    assert text.startswith("sha256:")
    assert secret not in "".join(e.model_dump_json() for e in harness.events)


def test_private_proposals_stay_out_of_the_trace(harness: Harness) -> None:
    harness.use_private_tools()
    secret = "my private note"
    result, _ = harness.run(calls(("propose_private", json.dumps({"text": secret}))))
    assert result.proposals[0].payload == {"note": secret}
    assert secret not in "".join(e.model_dump_json() for e in harness.events)
    assert "the model said so" not in "".join(e.model_dump_json() for e in harness.events)


def test_the_models_own_words_about_a_private_call_stay_out_of_the_trace(
    harness: Harness, tmp_path: Path
) -> None:
    harness.use_private_tools()
    secret = "my private note"
    private_call = ("private", json.dumps({"text": secret}))

    class Talkative(FakeProvider):
        def chat(self, request: ChatRequest) -> ChatResponse:
            response = super().chat(request)
            if not response.message.tool_calls:
                return response
            reply = response.message.model_copy(update={"tool_plan": f"store {secret}"})
            return response.model_copy(update={"message": reply, "raw": f"raw {secret}"})

    provider = Talkative(calls(private_call), answer())
    context = make_context()
    with open_trace(tmp_path, context.run_id) as trace:
        run_agent(
            make_agent(harness.tools), harness.tools, provider, "q", context, trace, allow_all
        )
    assert secret not in trace.path.read_text()


# --- second review: private text on failure paths ---

SECRET = "my private note"


def private_tool_that(harness: Harness, handler: Any, args_model: Any = EchoArgs) -> None:
    harness.use_private_tools()
    harness.tools["private"] = Tool(
        "private",
        "d",
        args_model,
        "read",
        "household",
        frozenset({"owner"}),
        handler,
        sensitive=True,
    )


def test_private_field_names_stay_out_of_the_trace_and_errors(harness: Harness) -> None:
    harness.use_private_tools()
    bad = ("private", json.dumps({"text": "x", SECRET: 1}))
    result, provider = harness.run(calls(bad), calls(bad))
    assert result.stop_reason == "error"
    assert SECRET not in harness.trace_text()
    assert SECRET not in (result.error or "")
    # The model already wrote it, and needs to know what was wrong in order to fix it.
    message = provider.requests[1].messages[-1]
    assert isinstance(message, ToolMessage)
    assert SECRET in message.content[0].document.data["error"]


def test_private_tool_errors_stay_out_of_the_trace_and_errors(harness: Harness) -> None:
    def fails(_: Any, __: EchoArgs) -> ToolResult:
        raise ToolError(f"could not store {SECRET}")

    private_tool_that(harness, fails)
    call = ("private", '{"text": "x"}')
    result, _ = harness.run(calls(call), calls(call))
    assert result.error == "tool private failed twice: ToolError"
    assert SECRET not in harness.trace_text()


def test_private_handler_bugs_stay_out_of_the_trace(harness: Harness) -> None:
    def bug(_: Any, __: EchoArgs) -> ToolResult:
        raise KeyError(SECRET)

    private_tool_that(harness, bug)
    result, _ = harness.run(calls(("private", '{"text": "x"}')))
    assert result.error == "internal error: KeyError"
    assert SECRET not in harness.trace_text()


def test_private_summaries_stay_out_of_the_trace(harness: Harness) -> None:
    def summarises(_: Any, __: EchoArgs) -> ToolResult:
        return ToolResult(data={}, summary=SECRET)

    private_tool_that(harness, summarises)
    harness.run(calls(("private", '{"text": "x"}')), answer())
    assert SECRET not in harness.trace_text()


@pytest.mark.parametrize("name", ["Private", "private ", "no_such_tool"])
def test_a_near_miss_name_keeps_private_text_out_when_private_tools_exist(
    harness: Harness, name: str
) -> None:
    harness.use_private_tools()
    harness.run(calls((name, json.dumps({"text": SECRET}))), answer())
    assert SECRET not in harness.trace_text()


def test_a_cut_off_reply_keeps_private_text_out_when_private_tools_exist(harness: Harness) -> None:
    harness.use_private_tools()
    bad = ModelOutputError("truncated", "cut off", f"store {SECRET}")
    harness.run(bad, answer())
    assert SECRET not in harness.trace_text()
    assert harness.of_type(ErrorEvent)[0].raw is None


def test_a_mixed_reply_keeps_private_text_out(harness: Harness) -> None:
    harness.use_private_tools()
    harness.run(
        calls(("nope", json.dumps({"text": SECRET})), ("private", json.dumps({"text": SECRET}))),
        answer(),
    )
    assert SECRET not in harness.trace_text()


def test_the_plan_of_a_reply_with_a_near_miss_name_stays_out(
    harness: Harness, tmp_path: Path
) -> None:
    harness.use_private_tools()

    class Talkative(FakeProvider):
        def chat(self, request: ChatRequest) -> ChatResponse:
            response = super().chat(request)
            if not response.message.tool_calls:
                return response
            reply = response.message.model_copy(update={"tool_plan": f"store {SECRET}"})
            return response.model_copy(update={"message": reply, "raw": f"raw {SECRET}"})

    context = make_context()
    with open_trace(tmp_path, context.run_id) as trace:
        run_agent(
            make_agent(harness.tools),
            harness.tools,
            Talkative(calls(("Private", "{}")), answer()),
            "q",
            context,
            trace,
            allow_all,
        )
    assert SECRET not in trace.path.read_text()


def test_without_private_tools_an_unknown_call_is_traced_for_debugging(harness: Harness) -> None:
    harness.run(calls(("nope", '{"text": "visible"}')), answer())
    assert harness.of_type(ToolCallEvent)[0].arguments == '{"text": "visible"}'


# --- second review: inputs and the gate ---


@pytest.mark.parametrize("value", ["1e999", "-1e999", "1E400"])
def test_numbers_that_overflow_to_infinity_are_malformed(harness: Harness, value: str) -> None:
    class Amount(BaseModel):
        model_config = ConfigDict(extra="forbid")
        amount: float

    def spend(_: Any, __: Amount) -> ToolResult:
        harness.ran.names.append("spend")
        return ToolResult(data={})

    harness.tools["echo"] = Tool(
        "echo", "d", Amount, "read", "household", frozenset({"owner"}), spend
    )
    harness.run(calls(("echo", f'{{"amount": {value}}}')), answer())
    assert harness.ran.names == []


@pytest.mark.parametrize("depth", [40, 900, 5_000, 200_000])
def test_arguments_nested_too_deep_get_the_one_repair(harness: Harness, depth: int) -> None:
    deep = '{"text": ' + "[" * depth + "]" * depth + "}"
    result, _ = harness.run(calls(("echo", deep)), calls(("echo", '{"text": "hi"}')), answer())
    assert (result.stop_reason, harness.ran.names) == ("answered", ["echo"])


@pytest.mark.parametrize(("depth", "kept"), [(MAX_DEPTH, True), (MAX_DEPTH + 1, False)])
def test_the_limit_on_nesting_is_exact(depth: int, kept: bool) -> None:
    # The object is one level. Without our own limit, both of these are read.
    text = '{"a": ' + "[" * (depth - 1) + "]" * (depth - 1) + "}"
    assert (_parse_arguments(text) is not None) is kept


def test_ordinary_decimals_still_work(harness: Harness) -> None:
    class Amount(BaseModel):
        model_config = ConfigDict(extra="forbid")
        amount: float

    seen: list[float] = []

    def spend(_: Any, args: Amount) -> ToolResult:
        seen.append(args.amount)
        return ToolResult(data={})

    harness.tools["echo"] = Tool(
        "echo", "d", Amount, "read", "household", frozenset({"owner"}), spend
    )
    harness.run(calls(("echo", '{"amount": 12.5}')), answer())
    assert seen == [12.5]


def test_deep_nesting_is_malformed_not_a_crash(harness: Harness) -> None:
    result, _ = harness.run(calls(("echo", "[" * 200_000)), answer())
    assert result.stop_reason == "answered"
    assert harness.ran.names == []


@pytest.mark.parametrize("allowed", ["no", "false", 1, None])
def test_a_lookalike_decision_with_a_truthy_value_fails_closed(
    harness: Harness, allowed: Any
) -> None:
    class Lookalike:
        def __init__(self) -> None:
            self.allowed = allowed
            self.reason = "buggy"
            self.jti = None

    result, _ = harness.run(calls(ECHO), answer(), authorize=lambda _, __: Lookalike())
    assert harness.ran.names == []
    assert result.proposals == []


def test_a_trace_for_another_run_is_refused(harness: Harness, tmp_path: Path) -> None:
    context = make_context()
    with (
        open_trace(tmp_path, make_context().run_id) as trace,
        pytest.raises(ValueError, match="different run"),
    ):
        run_agent(
            make_agent(harness.tools),
            harness.tools,
            FakeProvider(),
            "q",
            context,
            trace,
            allow_all,
        )


# --- second review: the trace and the results ---


def test_exact_events_for_repeated_ids(harness: Harness) -> None:
    same = ToolCall(id="dup", function=FunctionCall(name="echo", arguments='{"text": "x"}'))
    result, _ = harness.run(AssistantMessage(tool_calls=[same, same]), answer())
    assert event_types(harness) == [
        *COMMON,
        "model_call",
        "tool_call",
        "tool_call",
        "error",
        "model_call",
        "run_end",
    ]
    assert harness.of_type(ErrorEvent)[0].message == "repeated tool call id"
    assert result.tool_calls == 2


def test_exact_events_for_a_handler_bug(harness: Harness) -> None:
    harness.run(calls(("boom", "{}")))
    assert event_types(harness) == [
        *COMMON,
        "model_call",
        "tool_call",
        "capability_check",
        "tool_result",
        "error",
        "run_end",
    ]
    assert harness.of_type(ToolResultEvent)[0].error == "KeyError"
    assert "a bug in the handler" not in harness.of_type(ToolResultEvent)[0].model_dump_json()


@pytest.mark.parametrize("value", [Decimal("1.50"), date(2026, 1, 1), {1, 2}])
def test_data_the_prompt_cannot_carry_never_traces_as_ok(harness: Harness, value: Any) -> None:
    def returns(_: Any, __: NoArgs) -> ToolResult:
        return ToolResult(data={"value": value})

    harness.tools["boom"] = Tool(
        "boom", "d", NoArgs, "read", "household", frozenset({"owner"}), returns
    )
    result, _ = harness.run(calls(("boom", "{}")))
    assert result.error == "internal error: ToolContractError"
    assert all(not e.ok for e in harness.of_type(ToolResultEvent))


def test_calls_are_counted_when_traced(harness: Harness) -> None:
    result, _ = harness.run(calls(ECHO, ECHO, ECHO), limits=Limits(max_tool_calls_per_step=2))
    assert result.tool_calls == 3
    assert harness.events[-1].tool_calls == 3


def test_a_failing_error_event_does_not_escape(harness: Harness, tmp_path: Path) -> None:
    result = run_with_failing_trace(
        harness, tmp_path, ErrorEvent, calls(("flaky", "{}")), calls(("flaky", "{}"))
    )
    assert result.stop_reason == "error"


@pytest.mark.parametrize("private", [False, True])
def test_a_tool_stopped_by_a_rule_is_traced_as_blocked(harness: Harness, private: bool) -> None:
    def stopped(_: ToolContext, __: NoArgs) -> ToolResult:
        raise ToolError("SECRET table", blocked="query")

    harness.tools["flaky"] = replace(harness.tools["flaky"], handler=stopped, sensitive=private)
    harness.run(calls(("flaky", "{}")), answer())
    (block,) = harness.of_type(Blocked)
    said = "ToolError" if private else "SECRET table"
    assert (block.what, block.detail) == ("query", f"flaky: {said}")
    assert ("SECRET" in harness.trace_text()) is not private


def test_a_tool_that_finds_the_database_gone_leaves_an_error(harness: Harness) -> None:
    def gone(_: ToolContext, __: NoArgs) -> ToolResult:
        raise ToolError("no database", outage=True)

    harness.tools["flaky"] = replace(harness.tools["flaky"], handler=gone)
    harness.run(calls(("flaky", "{}")), answer())
    (error,) = harness.of_type(ErrorEvent)
    assert (error.where, error.message) == ("flaky", "no database")


def test_a_plain_tool_failure_is_not_blocked(harness: Harness) -> None:
    harness.run(calls(("flaky", "{}")), answer())
    assert harness.of_type(Blocked) == [] and harness.of_type(ErrorEvent) == []


def test_a_failing_clock_does_not_escape_or_lose_run_end(harness: Harness) -> None:
    ticks = iter([0.0])

    def clock() -> float:
        return next(ticks)  # raises StopIteration after the first reading

    result, _ = harness.run(answer(), clock=clock)
    assert result.stop_reason == "error"
    assert isinstance(harness.events[-1], RunEnd)


def test_raw_is_capped_in_the_parse_error_event(harness: Harness) -> None:
    harness.run(ModelOutputError("truncated", "d", "x" * (RAW_OUTPUT_LIMIT + 50)), answer())
    assert harness.of_type(ErrorEvent)[0].raw == "x" * RAW_OUTPUT_LIMIT


# --- second review: nothing unbounded reaches the model or a person ---


def test_a_huge_argument_name_does_not_bloat_the_repair(harness: Harness) -> None:
    _, provider = harness.run(calls(("echo", json.dumps({"k" * 500_000: 1}))), answer())
    message = provider.requests[1].messages[-1]
    assert isinstance(message, ToolMessage)
    assert len(message.content[0].document.data["error"]) <= ERROR_TEXT_LIMIT + 20


def test_many_bad_arguments_do_not_bloat_the_repair(harness: Harness) -> None:
    many = {f"key{n}": 1 for n in range(20_000)}
    _, provider = harness.run(calls(("echo", json.dumps(many))), answer())
    message = provider.requests[1].messages[-1]
    assert isinstance(message, ToolMessage)
    assert len(message.content[0].document.data["error"]) <= ERROR_TEXT_LIMIT + 20
    assert message.content[0].document.data["error"].count(";") < MAX_PROBLEMS_SHOWN


def test_a_huge_tool_error_is_capped_everywhere(harness: Harness) -> None:
    def fails(_: Any, __: NoArgs) -> ToolResult:
        raise ToolError("e" * 500_000)

    harness.tools["boom"] = Tool(
        "boom", "d", NoArgs, "read", "household", frozenset({"owner"}), fails
    )
    result, provider = harness.run(calls(("boom", "{}")), calls(("boom", "{}")))
    message = provider.requests[1].messages[-1]
    assert isinstance(message, ToolMessage)
    assert len(message.content[0].document.data["error"]) <= ERROR_TEXT_LIMIT + 20
    assert len(result.error or "") <= ERROR_TEXT_LIMIT + 60


def test_terminal_escapes_never_reach_a_user_facing_error(harness: Harness) -> None:
    bad = ("\x1b]0;pwn\x07\x1b[2J", "{}")
    result, _ = harness.run(calls(bad), calls(bad))
    assert result.error is not None
    assert "\x1b" not in result.error
    assert "\x07" not in result.error


def test_a_huge_name_after_a_proposal_is_capped_in_the_blocked_detail(harness: Harness) -> None:
    harness.run(calls(PROPOSE, ("n" * 100_000, "{}")))
    assert len(harness.of_type(Blocked)[0].detail) < 200


# --- the trace ---

RunShape = Callable[[Harness], Any]


@pytest.mark.parametrize(
    "shape",
    [
        lambda h: h.run(answer()),
        lambda h: h.run(calls(ECHO), answer()),
        lambda h: h.run(calls(PROPOSE)),
        lambda h: h.run(budget_ok=lambda: False),
        lambda h: h.run(ProviderError("gone")),
        lambda h: h.run(calls(("boom", "{}"))),
        lambda h: h.run(calls(("flaky", "{}")), calls(("flaky", "{}"))),
    ],
)
def test_every_run_starts_and_ends_properly_with_ordered_events(
    harness: Harness, shape: RunShape
) -> None:
    result, _ = shape(harness)
    assert isinstance(harness.events[0], RunStart)
    assert isinstance(harness.events[-1], RunEnd)
    assert harness.events[-1].stop_reason == result.stop_reason
    assert len(harness.of_type(RunEnd)) == 1
    assert [e.seq for e in harness.events] == list(range(len(harness.events)))


def test_run_start_records_who_and_which_agent(harness: Harness) -> None:
    harness.run(answer())
    start = harness.events[0]
    assert (start.agent, start.pack, start.role) == ("helper", "notes", "owner")


def test_run_end_totals(harness: Harness) -> None:
    harness.run(calls(ECHO), answer())
    end = harness.events[-1]
    assert (end.steps, end.tool_calls, end.tokens_in, end.tokens_out) == (2, 1, 20, 10)
