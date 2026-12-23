"""The agent loop: model, tools, repeat, until something says stop.

The model is never trusted. Every call is checked here, and every decision is traced. See
docs/technical-design.md section 3 for the stop conditions and failure rules.
"""

import contextlib
import json
import math
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, NoReturn, Protocol, cast
from uuid import UUID, uuid4

from pydantic import BaseModel, ValidationError

import redoubt
from redoubt.agents import AgentSpec, AnyTool
from redoubt.approvals import ProposalError
from redoubt.injection import (
    check_data,
    content_hash,
    sanitize,
    sanitize_value,
    strip_controls,
    strip_controls_value,
)
from redoubt.messages import (
    AssistantMessage,
    Document,
    DocumentContent,
    FunctionCall,
    Message,
    SystemMessage,
    TextContent,
    ToolCall,
    ToolMessage,
    UserMessage,
    too_deep,
)
from redoubt.providers.base import (
    ChatRequest,
    ModelOutputError,
    ModelProvider,
    ProviderError,
    Usage,
)
from redoubt.tools import Proposal, ToolContext, ToolContractError, ToolError, ToolResult
from redoubt.trace import (
    RAW_OUTPUT_LIMIT,
    Blocked,
    CapabilityCheck,
    ErrorEvent,
    InjectionCheck,
    MemoryRead,
    ModelCall,
    ProposalEvent,
    RouteEvent,
    RunEnd,
    RunStart,
    ToolCallEvent,
    ToolResultEvent,
    TraceWriter,
    clean_text,
)

StopReason = Literal["answered", "awaiting_approval", "budget_exhausted", "limit_reached", "error"]
TOOL_NAME_IN_ERRORS = 64
ERROR_TEXT_LIMIT = 1000
MAX_PROBLEMS_SHOWN = 5
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
MEMORY_CALL_ID = "member_notes"
MEMORY_TOOL_NAME = "read_member_notes"
DATA_CALL_ID = "job_data"
DATA_TOOL_NAME = "read_job_data"


@dataclass(frozen=True)
class Limits:
    max_steps: int = 8  # model calls in a run
    max_tool_calls_per_step: int = 4
    # Checked between model calls and between tool calls. Sync code can't be interrupted, so
    # providers and tools get the time left and must enforce it themselves.
    wall_clock_seconds: float = 60.0


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    jti: str | None = None

    def __post_init__(self) -> None:
        # Fail closed: a truthy non-bool from a buggy authorizer must not open the gate.
        if not isinstance(self.allowed, bool):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("Decision.allowed must be a bool")


class Authorizer(Protocol):
    """Decides whether this run may call this tool. In production, `access.RunAccess`."""

    def __call__(self, tool: AnyTool, context: ToolContext) -> Decision: ...


class AccessError(Exception):
    """Whether the run may do something could not be found out. Ends the run: a check that failed
    is not a yes. The message is safe to show."""


class ModelRouter(Protocol):
    """Picks the model before each call. In production, `routing.Router`."""

    notices: list[str]  # for the person: warnings, and each step down
    rules_only: bool  # no model may be used any more

    def choose(self) -> ModelProvider | None:
        """None when no model may be used. Traces the choice."""
        ...

    def used(self, provider: ModelProvider, usage: Usage) -> None: ...

    def failed(self, provider: ModelProvider) -> bool:
        """True if another model takes over."""
        ...


class OneModel:
    """Always the same model, and no caps. For tests: production runs get a Router."""

    def __init__(
        self,
        provider: ModelProvider,
        trace: TraceWriter,
        reason: str,
        budget_ok: Callable[[], bool],
    ) -> None:
        self.notices: list[str] = []
        self.rules_only = False
        self._provider = provider
        self._trace = trace
        self._reason = reason
        self._budget_ok = budget_ok
        self._traced = False

    def choose(self) -> ModelProvider | None:
        if not self._traced:
            self._trace.emit(
                RouteEvent,
                route=self._provider.route,
                provider=self._provider.name,
                reason=self._reason,
            )
            self._traced = True
        return self._provider if self._budget_ok() else None

    def used(self, provider: ModelProvider, usage: Usage) -> None:
        pass

    def failed(self, provider: ModelProvider) -> bool:
        return False


# Stores a proposal and puts it in the trace. Returns its id, or raises ProposalError.
StoreProposal = Callable[[AnyTool, Proposal, ToolContext], UUID]
# Called with the stop reason and the tokens in and out, before the run_end.
EndRun = Callable[[StopReason, int, int], None]


@dataclass(frozen=True)
class MemoryNote:
    """One live memory entry for this run. The text stays out of the trace: only the id goes in."""

    id: UUID
    text: str


@dataclass(frozen=True)
class ToolOutcome:
    """One non-sensitive tool call, in the order it ran: a result, or the error the model saw."""

    tool: str
    result: ToolResult | None = None
    error: str | None = None


@dataclass
class RunResult:
    run_id: UUID
    stop_reason: StopReason
    answer: str | None = None
    error: str | None = None
    proposals: list[Proposal] = field(default_factory=lambda: [])
    # Every non-sensitive tool call's outcome, in order, so the caller can show the person the data
    # itself rather than the model's account of it, and can tell when the last call failed.
    outcomes: list[ToolOutcome] = field(default_factory=lambda: [])
    steps: int = 0
    tool_calls: int = 0
    notices: list[str] = field(default_factory=lambda: [])  # what the router has to say
    rules_only: bool = False  # no model may be used, so the caller may answer from rules


class _Stop(Exception):
    """Ends the run from anywhere inside it. Internal to this module."""

    reason: StopReason

    def __init__(self, reason: StopReason, error: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.error = error


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not a number")


def _finite_float(text: str) -> float:
    value = float(text)
    if math.isinf(value):
        raise ValueError(f"{text} is out of range")
    return value


def _parse_arguments(text: str) -> dict[str, Any] | None:
    """The call's arguments, or None if they are not a JSON object.

    json.loads accepts NaN and Infinity, and turns 1e999 into infinity. All of them slip past
    checks like `amount > 100`. Very large integers raise ValueError. Very deep
    nesting raises RecursionError here, or a little less deep, in whatever reads them next.
    """
    try:
        arguments = json.loads(text, parse_constant=_reject_constant, parse_float=_finite_float)
    except (ValueError, RecursionError):
        return None
    if not isinstance(arguments, dict) or too_deep(cast(object, arguments)):
        return None
    return cast(dict[str, Any], arguments)


def _history_arguments(text: str) -> str:
    """Arguments safe to send back. A provider can't render ones that aren't a JSON object.

    Parsed first, because "\\u003c|" in the JSON text is a real "<|" once the template decodes it.
    """
    arguments = _parse_arguments(text)
    return "{}" if arguments is None else json.dumps(sanitize_value(arguments), ensure_ascii=False)


def _for_history(reply: AssistantMessage) -> AssistantMessage:
    """A copy to send back. The model's own text can repeat what it read, so it is data too."""
    content = [TextContent(text=sanitize(part.text)) for part in reply.content or []]
    calls = [
        ToolCall(
            id=call.id,
            function=FunctionCall(
                name=sanitize(call.function.name),
                arguments=_history_arguments(call.function.arguments),
            ),
        )
        for call in reply.tool_calls or []
    ]
    return reply.model_copy(
        update={
            "tool_plan": sanitize(reply.tool_plan) if reply.tool_plan else reply.tool_plan,
            "content": content if reply.content else reply.content,
            "tool_calls": calls,
        }
    )


def _history_fields(message: AssistantMessage) -> list[Any]:
    """The parts of a reply that sanitize can change, to compare before and after."""
    return [
        message.tool_plan,
        *(part.text for part in message.content or []),
        *(call.function.name for call in message.tool_calls or []),
        *(_parse_arguments(call.function.arguments) or {} for call in message.tool_calls or []),
    ]


def _short(text: str) -> str:
    """Safe to show a person or send back to the model: bounded, with no terminal escapes."""
    cleaned = _CONTROL_CHARACTERS.sub(" ", clean_text(text))
    if len(cleaned) > ERROR_TEXT_LIMIT:
        return f"{cleaned[:ERROR_TEXT_LIMIT]}... [truncated]"
    return cleaned


class _Run:
    """One run's state. A class, so the helpers below don't pass six arguments around."""

    def __init__(
        self,
        agent: AgentSpec,
        tools: dict[str, AnyTool],
        router: ModelRouter,
        context: ToolContext,
        trace: TraceWriter,
        authorize: Authorizer,
        limits: Limits,
        clock: Callable[[], float],
        memory: Sequence[MemoryNote],
        store: StoreProposal | None,
        end: EndRun | None,
    ) -> None:
        self.agent = agent
        self.memory = memory
        self.store = store
        self.end = end
        self.tools = tools
        self.router = router
        self.trace = trace
        self.authorize = authorize
        self.limits = limits
        self.clock = clock
        self.started = clock()
        self.context = replace(context, seconds_left=self.seconds_left)
        self.result = RunResult(run_id=context.run_id, stop_reason="error")
        self.malformed = 0
        self.tool_failures: Counter[str] = Counter()
        self.seen_call_ids: set[str] = set()
        # With a private tool or memory around, a near-miss name or a cut-off reply may hold
        # private text.
        self.has_sensitive = bool(memory) or any(tool.sensitive for tool in tools.values())
        # Whether the model has read private text, or written some itself for a private tool.
        # From then on its prose may repeat it in other words.
        self.private_seen = bool(memory)
        for note in memory:
            trace.private.add(note.text)
        self.stored: list[UUID] = []  # proposals now waiting, whatever happens to the run
        self.tokens_in = 0
        self.tokens_out = 0

    def seconds_left(self) -> float:
        return self.limits.wall_clock_seconds - (self.clock() - self.started)

    def check_time(self) -> None:
        if self.seconds_left() <= 0:
            self.trace.emit(Blocked, what="limit", detail="wall clock limit reached")
            raise _Stop("limit_reached", "the run reached its time limit")

    def traced_prose(self, text: str | None, private: bool = False) -> str | None:
        return content_hash(text) if text and (private or self.private_seen) else text

    def traced_arguments(self, call: ToolCall, tool: AnyTool | None) -> str:
        text = call.function.arguments
        if tool.sensitive if tool else self.has_sensitive:
            return content_hash(text)
        if not self.private_seen:
            return text
        # Decoded, so that a quote written as \u0053ECRET is found when the trace is written.
        arguments = _parse_arguments(text)
        return (
            content_hash(text) if arguments is None else json.dumps(arguments, ensure_ascii=False)
        )

    def emit_tool_call(self, call: ToolCall) -> AnyTool | None:
        tool = self.tools.get(call.function.name)
        self.result.tool_calls += 1
        self.trace.emit(
            ToolCallEvent,
            call_id=call.id,
            tool=call.function.name,
            arguments=self.traced_arguments(call, tool),
            effect=tool.effect if tool else None,
        )
        return tool

    def count_malformed(self, why: str) -> None:
        """The first malformed reply gets one repair. A second ends the run. No retry loops."""
        self.malformed += 1
        if self.malformed >= 2:
            raise _Stop("error", f"the model produced two malformed replies: {_short(why)}")

    def document(self, call_id: str, data: dict[str, Any], *, private: bool = False) -> ToolMessage:
        """The one way a tool result, error, or memory note becomes a message for the model."""
        checked = check_data(data, self.tools, private=private)
        message = ToolMessage(
            tool_call_id=call_id,
            content=[DocumentContent(document=Document(data=checked.data))],
        )
        self.trace.emit(
            InjectionCheck,
            call_id=call_id,
            fields_checked=checked.fields_checked,
            neutralized=checked.neutralized,
            flagged=[
                {"field": flag.field, "pattern": flag.pattern, "original": flag.original}
                for flag in checked.flagged
            ],
        )
        for flag in checked.flagged:
            detail = f"{call_id} {flag.field}: {flag.pattern}"
            self.trace.emit(Blocked, what="injection", detail=detail)
        return message

    def malformed_call(self, call: ToolCall, why: str, traced: str | None = None) -> ToolMessage:
        """`traced` replaces `why` everywhere but the reply to the model, for private tools."""
        recorded = traced if traced is not None else why
        self.trace.emit(ToolResultEvent, call_id=call.id, ok=False, error=_short(recorded))
        self.count_malformed(recorded)
        # With private text around, a near-miss tool name or a bad argument's name may quote it.
        return self.document(call.id, {"error": _short(why)}, private=self.has_sensitive)

    def handle_call(self, call: ToolCall) -> ToolMessage:
        name = call.function.name
        tool = self.emit_tool_call(call)
        if tool is None:
            return self.malformed_call(call, f"unknown tool {name[:TOOL_NAME_IN_ERRORS]}")
        raw_arguments = _parse_arguments(call.function.arguments)
        if raw_arguments is None:
            return self.malformed_call(call, "arguments are not a valid JSON object")

        decision = self.authorize(tool, self.context)
        self.trace.emit(
            CapabilityCheck,
            tool=name,
            effect=tool.effect,
            jti=decision.jti,
            allowed=decision.allowed,
            reason=decision.reason,
        )
        if decision.allowed is not True:  # only a real True opens the gate, not a truthy "no"
            # Never retried, and not a malformed call. The model may still answer without it.
            self.trace.emit(Blocked, what="capability", detail=f"{name}: {decision.reason}")
            self.trace.emit(ToolResultEvent, call_id=call.id, ok=False, error="not permitted")
            return self.document(call.id, {"error": "not permitted for your role"})

        try:
            arguments: BaseModel = tool.parse(raw_arguments)
        except ValidationError as exc:
            errors = exc.errors()
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc'])[:TOOL_NAME_IN_ERRORS]}: {e['msg']}"
                for e in errors[:MAX_PROBLEMS_SHOWN]
            )
            # Field names and validator messages can quote the private text itself.
            traced = f"invalid arguments: {len(errors)} problems" if tool.sensitive else None
            return self.malformed_call(call, f"invalid arguments: {problems}", traced)

        started = self.clock()
        try:
            outcome = tool.run(self.context, arguments)
        except ToolError as exc:
            message = _short(str(exc))
            if tool.sensitive:
                self.trace.private.add(message)
            recorded = "ToolError" if tool.sensitive else message
            if exc.blocked is not None:
                self.trace.emit(Blocked, what=exc.blocked, detail=f"{name}: {recorded}")
            if exc.outage:
                self.trace.emit(ErrorEvent, where=name, message=recorded, recoverable=True)
            return self.tool_failed(call, tool, message, recorded)
        except Exception as exc:
            self.trace.emit(ToolResultEvent, call_id=call.id, ok=False, error=type(exc).__name__)
            if tool.sensitive:  # an exception's text can quote the private arguments
                raise _Stop("error", f"internal error: {type(exc).__name__}") from None
            raise
        duration_ms = int((self.clock() - started) * 1000)

        if isinstance(outcome, Proposal):
            return self.record_proposal(call, tool, outcome, duration_ms)
        return self.record_result(call, tool, outcome, duration_ms)

    def tool_failed(
        self, call: ToolCall, tool: AnyTool, message: str, recorded: str
    ) -> ToolMessage:
        """The model sees `message` and may try once more. The trace gets `recorded`."""
        self.tool_failures[tool.name] += 1
        self.trace.emit(ToolResultEvent, call_id=call.id, ok=False, error=recorded)
        if not tool.sensitive:
            self.result.outcomes.append(ToolOutcome(tool.name, error=message))
        if self.tool_failures[tool.name] >= 2:
            raise _Stop("error", f"tool {tool.name} failed twice: {recorded}")
        return self.document(call.id, {"error": message}, private=tool.sensitive)

    def record_result(
        self, call: ToolCall, tool: AnyTool, outcome: ToolResult, duration_ms: int
    ) -> ToolMessage:
        # Check first: data the prompt can't carry must not trace as ok. Dates and decimals, which
        # databases return, must be converted by the tool.
        try:
            json.dumps(outcome.data)
        except (TypeError, ValueError) as exc:
            raise ToolContractError(f"tool {tool.name} returned data that isn't JSON") from exc
        if tool.sensitive:
            self.trace.private.add(outcome.data)
        message = self.document(call.id, outcome.data, private=tool.sensitive)
        self.trace.emit(
            ToolResultEvent,
            call_id=call.id,
            ok=True,
            summary="" if tool.sensitive else outcome.summary,
            row_count=outcome.row_count,
            truncated=outcome.truncated,
            duration_ms=duration_ms,
        )
        if not tool.sensitive:  # only after the trace has it
            self.result.outcomes.append(ToolOutcome(tool.name, result=outcome))
        return message

    def record_proposal(
        self, call: ToolCall, tool: AnyTool, outcome: Proposal, duration_ms: int
    ) -> ToolMessage:
        # Stripped here, not only when drawn: a person must approve exactly what gets applied, and
        # a merchant name must not be able to redraw the approval card.
        proposal = replace(
            outcome,
            id=outcome.id or uuid4(),
            payload=strip_controls_value(outcome.payload),
            reason=strip_controls(outcome.reason),
        )
        if self.store is not None:
            try:
                stored = self.store(tool, proposal, self.context)
            except ProposalError as exc:
                recorded = "ProposalError" if tool.sensitive else _short(exc.traced)
                return self.tool_failed(call, tool, _short(str(exc)), recorded)
            except AccessError:  # in our own words, and safe
                raise
            except Exception as exc:
                if tool.sensitive:  # its text can quote the private payload
                    raise _Stop("error", f"internal error: {type(exc).__name__}") from None
                raise
            self.stored.append(stored)  # before anything else can fail
            proposal = replace(proposal, id=stored)
        else:
            payload = json.dumps(proposal.payload, default=str)
            self.trace.emit(
                ProposalEvent,
                proposal_id=proposal.id,
                kind=proposal.kind,
                payload={"sha256": content_hash(payload)} if tool.sensitive else proposal.payload,
                reason=content_hash(proposal.reason) if tool.sensitive else proposal.reason,
            )
        self.trace.emit(
            ToolResultEvent,
            call_id=call.id,
            ok=True,
            summary=f"proposed {proposal.kind}",
            duration_ms=duration_ms,
        )
        # Only after the trace has it: if it is not in the trace, it did not happen.
        self.result.proposals.append(proposal)
        return self.document(call.id, {"status": "awaiting_approval"})

    def choose(self) -> ModelProvider:
        provider = self.router.choose()
        if provider is None:
            self.trace.emit(Blocked, what="budget", detail="token budget used up")
            raise _Stop("budget_exhausted", "the token budget is used up")
        return provider

    def count(self, provider: ModelProvider, usage: Usage | None) -> None:
        if usage is not None:
            self.tokens_in += usage.tokens_in
            self.tokens_out += usage.tokens_out
            self.router.used(provider, usage)

    def model_turn(
        self, provider: ModelProvider, messages: list[Message], step: int
    ) -> AssistantMessage | None:
        """One model call. Returns None when the reply could not be parsed and may be retried."""
        request = ChatRequest(
            messages=messages,
            tools=[t.spec() for t in self.tools.values()],
            temperature=self.agent.temperature,
            timeout_seconds=max(self.seconds_left(), 0.0),
        )
        try:
            response = provider.chat(request)
        except ModelOutputError as exc:
            self.trace.emit(
                ErrorEvent,
                where="model_output",
                # The detail can quote the reply, which may hold private text in any words.
                message=exc.reason if self.has_sensitive else f"{exc.reason}: {exc.detail}",
                recoverable=self.malformed < 1,
                raw=None if self.has_sensitive else exc.raw[:RAW_OUTPUT_LIMIT],
            )
            self.count(provider, exc.usage)
            self.count_malformed(exc.reason)
            return None
        except ProviderError as exc:
            self.count(provider, exc.usage)
            another = self.router.failed(provider)
            self.trace.emit(ErrorEvent, where="provider", message=str(exc), recoverable=another)
            if not another:
                raise _Stop("error", f"the model is unavailable: {exc}") from exc
            # A different model, once. A router only ever moves down, so this can't go round.
            self.check_time()
            return self.model_turn(self.choose(), messages, step)

        self.count(provider, response.usage)
        reply = response.message
        # Private arguments would otherwise reach the trace through the model's own text.
        private = any(
            tool.sensitive if (tool := self.tools.get(call.function.name)) else self.has_sensitive
            for call in reply.tool_calls or []
        )
        self.trace.emit(
            ModelCall,
            step=step,
            provider=provider.name,
            tokens_in=response.usage.tokens_in,
            tokens_out=response.usage.tokens_out,
            latency_ms=response.latency_ms,
            temperature=request.temperature,
            seed=request.seed,
            tool_plan=self.traced_prose(reply.tool_plan, private),
            raw_output=self.traced_prose((response.raw or "")[:RAW_OUTPUT_LIMIT] or None, private),
        )
        return reply

    def run_calls(self, calls: list[ToolCall], messages: list[Message]) -> None:
        # Before any of them is traced: an earlier call may quote what a later one is given.
        for call in calls:
            tool = self.tools.get(call.function.name)
            if tool is not None and tool.sensitive:
                self.private_seen = True
                arguments = _parse_arguments(call.function.arguments)
                self.trace.private.add(call.function.arguments if arguments is None else arguments)
        for index, call in enumerate(calls):
            self.check_time()
            messages.append(self.handle_call(call))
            if self.result.proposals:
                # The loop never continues past a proposal, not even within one step.
                for later in calls[index + 1 :]:
                    self.emit_tool_call(later)
                    detail = f"{later.function.name[:TOOL_NAME_IN_ERRORS]}: after a proposal"
                    self.trace.emit(Blocked, what="proposal", detail=detail)
                raise _Stop("awaiting_approval")

    def question(self, user_input: str) -> UserMessage:
        """Tokens are neutralized but nothing is scanned: the member may ask about anything."""
        cleaned = sanitize(user_input)
        if cleaned != user_input:
            self.trace.emit(InjectionCheck, call_id="user_input", fields_checked=1, neutralized=1)
        return UserMessage(content=cleaned)

    def memory_turn(self) -> list[Message]:
        """Memory goes in as a document, like a tool result, and never in a system or user turn.

        The model did not call this tool. No handler sits behind it and it is not in the tool list.
        """
        self.trace.emit(MemoryRead, entry_ids=[note.id for note in self.memory])
        self.seen_call_ids.add(MEMORY_CALL_ID)
        call = ToolCall(
            id=MEMORY_CALL_ID, function=FunctionCall(name=MEMORY_TOOL_NAME, arguments="{}")
        )
        notes = {"member_notes": [note.text for note in self.memory]}
        return [
            AssistantMessage(tool_calls=[call]),
            self.document(MEMORY_CALL_ID, notes, private=True),
        ]

    def data_turn(self, data: dict[str, Any]) -> list[Message]:
        """What a job works on, as a document: the same shape as memory, for the same reason."""
        self.seen_call_ids.add(DATA_CALL_ID)
        call = ToolCall(id=DATA_CALL_ID, function=FunctionCall(name=DATA_TOOL_NAME, arguments="{}"))
        return [AssistantMessage(tool_calls=[call]), self.document(DATA_CALL_ID, data)]

    def history(self, reply: AssistantMessage) -> AssistantMessage:
        cleaned = _for_history(reply)
        before, after = _history_fields(reply), _history_fields(cleaned)
        changed = sum(old != new for old, new in zip(before, after, strict=True))
        if changed:
            self.trace.emit(
                InjectionCheck,
                call_id="model_history",
                fields_checked=len(before),
                neutralized=changed,
            )
        return cleaned

    def loop(self, user_input: str, data: dict[str, Any] | None) -> None:
        messages: list[Message] = [
            SystemMessage(content=self.agent.instructions),  # the pack's words, not data
            self.question(user_input),
        ]
        if self.memory:
            messages.extend(self.memory_turn())
        if data is not None:
            messages.extend(self.data_turn(data))
        while True:
            provider = self.choose()
            if self.result.steps >= self.limits.max_steps:
                self.trace.emit(Blocked, what="limit", detail="max steps reached")
                raise _Stop("limit_reached", "the run reached its step limit")
            self.check_time()

            self.result.steps += 1
            reply = self.model_turn(provider, messages, self.result.steps)
            if reply is None:
                messages.append(
                    UserMessage(content="Your last reply could not be read. Reply again.")
                )
                continue

            if not reply.tool_calls:
                answer = strip_controls("".join(part.text for part in reply.content or []))
                if not answer.strip():
                    raise _Stop("error", "the model replied with nothing")
                self.result.answer = answer
                raise _Stop("answered")

            if len(reply.tool_calls) > self.limits.max_tool_calls_per_step:
                for call in reply.tool_calls:
                    self.emit_tool_call(call)
                detail = f"{len(reply.tool_calls)} tool calls in one step"
                self.trace.emit(Blocked, what="limit", detail=detail)
                raise _Stop("limit_reached", detail)

            ids = [call.id for call in reply.tool_calls]
            if len(set(ids)) != len(ids) or self.seen_call_ids.intersection(ids):
                # Results are matched to calls by id, so a repeat would misattribute them.
                for call in reply.tool_calls:
                    self.emit_tool_call(call)
                self.trace.emit(
                    ErrorEvent,
                    where="model_output",
                    message="repeated tool call id",
                    recoverable=self.malformed < 1,
                )
                self.count_malformed("repeated tool call id")
                messages.append(UserMessage(content="Your last reply repeated a tool call id."))
                continue
            self.seen_call_ids.update(ids)

            # Every call gets a result, so the conversation stays valid for the next model call.
            messages.append(self.history(reply))
            self.run_calls(reply.tool_calls, messages)


def _check_boundary(
    agent: AgentSpec, tools: dict[str, AnyTool], context: ToolContext, trace: TraceWriter
) -> None:
    """The agent's tool list is the boundary, so the loop enforces it. A caller's bug, so it raises
    before anything runs: this is the one case where run_agent does raise."""
    if frozenset(tools) != agent.tools:
        raise ValueError(f"agent {agent.name}: tools must be exactly its declared tools")
    for name, tool in tools.items():
        if name != tool.name:
            raise ValueError(f"tool registered as {name} is named {tool.name}")
    if (context.agent, context.pack) != (agent.name, agent.pack):
        raise ValueError(f"context is for {context.agent}, not agent {agent.name}")
    if context.run_id != trace.run_id:
        raise ValueError("the trace belongs to a different run")


def run_agent(
    agent: AgentSpec,
    tools: dict[str, AnyTool],
    provider: ModelProvider,
    user_input: str,
    context: ToolContext,
    trace: TraceWriter,
    authorize: Authorizer,
    *,
    router: ModelRouter | None = None,
    route_reason: str = "agent_default",
    surface: str = "cli",
    eval_mode: bool = False,
    limits: Limits | None = None,
    budget_ok: Callable[[], bool] = lambda: True,
    clock: Callable[[], float] = time.monotonic,
    memory: Sequence[MemoryNote] = (),
    data: dict[str, Any] | None = None,
    begin: Callable[[], None] | None = None,
    store: StoreProposal | None = None,
    end: EndRun | None = None,
) -> RunResult:
    """Run one agent on one question.

    `begin`, `store` and `end` are the rest of what `authorize` belongs to: they mint the run's
    tokens, store its proposals and revoke the tokens. Without `store`, a proposal is only returned.
    `data` is what a job works on. The model gets it as a document, checked like a tool result.
    With `router`, it picks the model for each call and `provider` is not used.

    Nothing the model, a tool, or the authorizer does escapes as an exception, and a run_end is
    always attempted. Only a wrong setup (see _check_boundary) or an interrupt such as Ctrl-C is
    raised, and an interrupt still gets its run_end first.
    """
    _check_boundary(agent, tools, context, trace)
    router = router or OneModel(provider, trace, route_reason, budget_ok)
    run = _Run(
        agent,
        tools,
        router,
        context,
        trace,
        authorize,
        limits or Limits(),
        clock,
        memory,
        store,
        end,
    )
    result = run.result
    try:
        trace.emit(
            RunStart,
            session_id=context.session_id,
            membership_id=context.membership_id,
            role=context.role,
            surface=surface,
            agent=agent.name,
            pack=agent.pack,
            user_input=user_input,
            harness_version=redoubt.__version__,
            eval_mode=eval_mode,
            kind="question" if data is None else "job",
        )
        if begin is not None:
            begin()
        run.loop(user_input, data)
    except _Stop as stop:
        result.stop_reason = stop.reason
        result.error = strip_controls(stop.error) if stop.error else None
        if stop.reason == "error" and result.error:
            _emit_quietly(trace, where="loop", message=result.error)
    except AccessError as exc:
        result.stop_reason = "error"
        result.error = strip_controls(str(exc))
        _emit_quietly(trace, where="access", message=result.error)
    except Exception as exc:  # a harness or handler bug: end the run cleanly, with a record
        result.stop_reason = "error"
        result.error = f"internal error: {type(exc).__name__}"
        described = type(exc).__name__ if run.private_seen else _describe(exc)
        _emit_quietly(trace, where="harness", message=described)
    except BaseException:  # Ctrl-C and friends: record it, then let it through
        result.stop_reason = "error"
        result.error = "interrupted"
        raise
    finally:
        result.notices, result.rules_only = list(router.notices), router.rules_only
        _finish(run)
    return result


def _describe(exc: Exception) -> str:
    try:
        return repr(exc)
    except Exception:  # a broken __repr__ must not take the run down with it
        return type(exc).__name__


def _describe_safely(exc: Exception) -> str:
    """Our own words, or only the type: a database's words can quote its data."""
    return str(exc) if isinstance(exc, AccessError) else type(exc).__name__


def _emit_quietly(trace: TraceWriter, where: str, message: str) -> None:
    with contextlib.suppress(Exception):  # if the trace itself failed, _finish reports it
        trace.emit(ErrorEvent, where=where, message=message, recoverable=False)


def _waiting(run: _Run) -> str:
    """A stored proposal has its own trace event and needs a decision, even if the run failed."""
    return f"A proposed change was saved and is waiting: {', '.join(map(str, run.stored))}"


def _finish(run: _Run) -> None:
    """End the run's access, then write run_end. A proposal only survives a run that ended by
    proposing."""
    result = run.result
    if run.end is not None:
        try:
            run.end(result.stop_reason, run.tokens_in, run.tokens_out)
        except Exception as exc:  # the tokens expire by themselves, so the answer still stands
            _emit_quietly(run.trace, where="access", message=_describe_safely(exc))
    if run.stored and result.stop_reason != "awaiting_approval":
        result.error = f"{result.error or result.stop_reason}. {_waiting(run)}"
    if result.stop_reason != "awaiting_approval":
        result.proposals = []
    try:
        latency_ms = int((run.clock() - run.started) * 1000)
    except Exception:
        latency_ms = 0
    try:
        run.trace.emit(
            RunEnd,
            stop_reason=result.stop_reason,
            error=result.error,
            answer=run.traced_prose(result.answer),
            steps=result.steps,
            tool_calls=result.tool_calls,
            tokens_in=run.tokens_in,
            tokens_out=run.tokens_out,
            latency_ms=latency_ms,
        )
    except Exception as exc:
        # No record means it did not happen, so the caller must not act on this run's outcome.
        result.stop_reason = "error"
        result.error = f"the trace could not be written: {type(exc).__name__}"
        if run.stored:
            result.error += f". {_waiting(run)}"
        result.answer = None
        result.proposals = []
        result.outcomes = []
