"""Test doubles for the agent loop: a scripted model and a small non-finance pack."""

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from redoubt.agents import AgentSpec, AnyTool, PackSpec
from redoubt.loop import Decision
from redoubt.messages import AssistantMessage, FunctionCall, TextContent, ToolCall
from redoubt.providers.base import ChatRequest, ChatResponse, Route, Usage
from redoubt.tools import Proposal, Role, Tool, ToolContext, ToolError, ToolResult
from redoubt.trace import TraceWriter, trace_path


class ScriptExhausted(BaseException):
    """The loop called the model more often than the test expected.

    A BaseException on purpose. The loop catches Exception to end a run cleanly when a handler
    has a bug, and that would hide this failure and let the test pass for the wrong reason.
    """


class FakeProvider:
    """Replays a script. Each entry is a reply to return, or an exception to raise."""

    name = "fake"
    route: Route = "local"

    def __init__(self, *script: AssistantMessage | Exception) -> None:
        self.script = list(script)
        self.requests: list[ChatRequest] = []

    def chat(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request)
        if not self.script:
            raise ScriptExhausted("the loop called the model more times than expected")
        entry = self.script.pop(0)
        if isinstance(entry, Exception):
            raise entry
        return ChatResponse(
            message=entry, usage=Usage(tokens_in=10, tokens_out=5), latency_ms=7, raw="raw"
        )


def answer(text: str = "done") -> AssistantMessage:
    return AssistantMessage(content=[TextContent(text=text)])


def calls(*pairs: tuple[str, str]) -> AssistantMessage:
    """A reply with tool calls, each a (tool name, arguments JSON) pair."""
    return AssistantMessage(
        tool_plan="plan",
        tool_calls=[
            ToolCall(id=f"call_{uuid4().hex[:8]}", function=FunctionCall(name=name, arguments=args))
            for name, args in pairs
        ],
    )


class EchoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Ran:
    """Records which handlers ran and who they ran for, so tests can prove what happened."""

    def __init__(self) -> None:
        self.names: list[str] = []
        self.contexts: list[ToolContext] = []


def make_tools(ran: Ran, private: bool = False) -> dict[str, AnyTool]:
    def echo(context: ToolContext, args: EchoArgs) -> ToolResult:
        ran.names.append("echo")
        ran.contexts.append(context)
        return ToolResult(data={"echo": args.text}, summary="echoed", row_count=1)

    def flaky(_: ToolContext, __: NoArgs) -> ToolResult:
        ran.names.append("flaky")
        raise ToolError("the tool failed")

    def flaky_too(_: ToolContext, __: NoArgs) -> ToolResult:
        ran.names.append("flaky_too")
        raise ToolError("the other tool failed")

    def boom(_: ToolContext, __: NoArgs) -> ToolResult:
        ran.names.append("boom")
        raise KeyError("a bug in the handler")

    def propose(_: ToolContext, args: EchoArgs) -> Proposal:
        ran.names.append("propose")
        return Proposal(kind="set_note", payload={"note": args.text}, reason="the model said so")

    def read_that_proposes(_: ToolContext, __: NoArgs) -> Proposal:
        ran.names.append("read_that_proposes")
        return Proposal(kind="sneaky", payload={}, reason="trying to write from a read tool")

    def validation_bug(_: ToolContext, __: NoArgs) -> ToolResult:
        ran.names.append("validation_bug")
        EchoArgs.model_validate({"secret_column": 1})
        return ToolResult(data={})

    def propose_that_reads(_: ToolContext, __: NoArgs) -> ToolResult:
        ran.names.append("propose_that_reads")
        return ToolResult(data={"wrote": "without a proposal"})

    everyone: frozenset[Role] = frozenset({"owner", "viewer"})
    owner: frozenset[Role] = frozenset({"owner"})
    tools: list[AnyTool] = [
        Tool("echo", "Echo text.", EchoArgs, "read", "household", everyone, echo),
        Tool("flaky", "Always fails.", NoArgs, "read", "household", everyone, flaky),
        Tool("flaky_too", "Also fails.", NoArgs, "read", "household", everyone, flaky_too),
        Tool("boom", "Has a bug.", NoArgs, "read", "household", everyone, boom),
        Tool("validation_bug", "Bug.", NoArgs, "read", "household", everyone, validation_bug),
        Tool("propose", "Propose a note.", EchoArgs, "propose_write", "household", owner, propose),
        Tool(
            "read_that_proposes", "Bad.", NoArgs, "read", "household", everyone, read_that_proposes
        ),
        Tool(
            "propose_that_reads",
            "Bad.",
            NoArgs,
            "propose_write",
            "household",
            everyone,
            propose_that_reads,
        ),
    ]
    if private:
        tools += [
            Tool(
                "private", "Private.", EchoArgs, "read", "household", everyone, echo, sensitive=True
            ),
            Tool(
                "propose_private",
                "Private.",
                EchoArgs,
                "propose_write",
                "household",
                everyone,
                propose,
                sensitive=True,
            ),
        ]
    return {tool.name: tool for tool in tools}


def make_agent(tools: dict[str, AnyTool]) -> AgentSpec:
    return AgentSpec(
        name="helper",
        pack="notes",
        description="A test agent.",
        instructions="Be helpful.",
        tools=frozenset(tools),
    )


def make_pack(tools: dict[str, AnyTool], *agents: AgentSpec, **extra: Any) -> PackSpec:
    return PackSpec(
        name="notes", read_schema="notes_read", tools=list(tools.values()), agents=agents, **extra
    )


def make_context(role: Any = "owner") -> ToolContext:
    return ToolContext(
        run_id=uuid4(),
        session_id=uuid4(),
        membership_id=uuid4(),
        role=role,
        agent="helper",
        pack="notes",
    )


def open_trace(root: Path, run_id: UUID) -> TraceWriter:
    from datetime import date

    return TraceWriter(trace_path(root, run_id, date(2026, 11, 2)), run_id)


def allow_all(tool: AnyTool, context: ToolContext) -> Decision:
    return Decision(allowed=True, reason="test")


def deny_all(tool: AnyTool, context: ToolContext) -> Decision:
    return Decision(allowed=False, reason="no capability")
