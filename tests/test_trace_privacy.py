"""Private text the model has read must not reach the trace. ADR 0020, CLAUDE.md rule 11.

Each test drives `run_agent` with a script that quotes a note or a private tool's result, then
looks for the quote in the raw bytes of the trace file.
"""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fakes import (
    FakeProvider,
    allow_all,
    answer,
    calls,
    make_agent,
    make_context,
    open_trace,
)
from pydantic import BaseModel, ConfigDict

from redoubt.agents import AnyTool
from redoubt.loop import MemoryNote, RunResult, run_agent
from redoubt.messages import AssistantMessage
from redoubt.privacy import HIDDEN, PrivateText
from redoubt.providers.base import ChatRequest, ChatResponse, ModelOutputError
from redoubt.providers.r7b_template import parse_model_output
from redoubt.tools import Proposal, Role, Tool, ToolContext, ToolError, ToolResult
from redoubt.trace import ErrorEvent, ModelCall, RunEnd, RunStart, ToolCallEvent, read_trace

NOTE = "Visits to Marigold Clinic are expected"
QUOTE = "Marigold Clinic"
EVERYONE: frozenset[Role] = frozenset({"owner", "viewer"})


class Text(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = ""


def tools() -> dict[str, AnyTool]:
    def echo(_: ToolContext, args: Text) -> ToolResult:
        return ToolResult(data={"ok": True}, summary=args.text)

    def fails(_: ToolContext, args: Text) -> ToolResult:
        raise ToolError(f'syntax error at "{args.text}"', blocked="query")

    def outage(_: ToolContext, args: Text) -> ToolResult:
        raise ToolError(f"lost while reading {args.text}", outage=True)

    def crashes(_: ToolContext, args: Text) -> ToolResult:
        raise KeyError(args.text)

    def propose(_: ToolContext, args: Text) -> Proposal:
        return Proposal("note", {args.text: [args.text]}, args.text)

    def private(_: ToolContext, args: Text) -> ToolResult:
        return ToolResult(data={"visits": [{"where": NOTE}]})

    def private_fails(_: ToolContext, args: Text) -> ToolResult:
        raise ToolError(NOTE)

    owner: frozenset[Role] = frozenset({"owner"})
    listed: list[AnyTool] = [
        Tool("echo", "E.", Text, "read", "household", EVERYONE, echo),
        Tool("fails", "F.", Text, "read", "household", EVERYONE, fails),
        Tool("outage", "O.", Text, "read", "household", EVERYONE, outage),
        Tool("crashes", "C.", Text, "read", "household", EVERYONE, crashes),
        Tool("propose", "P.", Text, "propose_write", "household", owner, propose),
        Tool("private", "S.", Text, "read", "household", EVERYONE, private, sensitive=True),
        Tool("quiet", "Q.", Text, "read", "household", EVERYONE, private_fails, sensitive=True),
    ]
    return {tool.name: tool for tool in listed}


def run(
    tmp_path: Path, *script: Any, memory: Sequence[str] = (NOTE,), question: str = "q"
) -> tuple[str, list[Any], RunResult]:
    available, context = tools(), make_context()
    with open_trace(tmp_path, context.run_id) as trace:
        result = run_agent(
            make_agent(available),
            available,
            FakeProvider(*script),
            question,
            context,
            trace,
            allow_all,
            memory=[MemoryNote(uuid4(), text) for text in memory],
        )
    return trace.path.read_text(), read_trace(trace.path), result


def call(tool: str, text: str = QUOTE) -> AssistantMessage:
    return calls((tool, json.dumps({"text": text})))


def planned(plan: str) -> AssistantMessage:
    return replace_plan(call("echo", "fine"), plan)


def replace_plan(message: AssistantMessage, plan: str) -> AssistantMessage:
    return message.model_copy(update={"tool_plan": plan})


QUOTES: dict[str, tuple[Any, ...]] = {
    "plan": (planned(f"I know about {QUOTE}"), answer()),
    "answer": (answer(f"You expect {QUOTE}"),),
    "arguments": (call("echo"), answer()),
    "tool error": (call("fails"), answer()),
    "outage": (call("outage"), answer()),
    "crash": (call("crashes"),),
    "proposal": (call("propose"),),
    "unknown tool": (calls((QUOTE, "{}")), answer()),
    "bad arguments": (calls(("echo", json.dumps({"text": [QUOTE]}))), answer()),
    "broken arguments": (calls(("echo", f'{{"text": "{QUOTE}')), answer()),
    "malformed reply": (ModelOutputError("truncated", QUOTE, f"it says {QUOTE}"), answer()),
    "run error": (call("fails"), call("fails")),
}


@pytest.mark.parametrize("name", QUOTES)
def test_a_quoted_note_is_nowhere_in_the_trace(tmp_path: Path, name: str) -> None:
    raw, _, _ = run(tmp_path, *QUOTES[name])
    assert "marigold" not in raw.casefold()


@pytest.mark.parametrize("name", QUOTES)
def test_the_same_scripts_do_reach_the_trace_without_a_note(tmp_path: Path, name: str) -> None:
    """So the test above passes because the text was hidden, not because it was never written."""
    raw, _, _ = run(tmp_path, *QUOTES[name], memory=())
    if name == "broken arguments":  # with a private tool around, these are always hashed
        pytest.skip("hidden for its own reason")
    assert "Marigold" in raw or name in ("unknown tool", "malformed reply")


@pytest.mark.parametrize("name", QUOTES)
@pytest.mark.parametrize("source", ["private", "quiet"])
def test_a_quoted_private_result_is_nowhere_in_the_trace(
    tmp_path: Path, name: str, source: str
) -> None:
    raw, _, _ = run(tmp_path, call(source, "x y"), *QUOTES[name], memory=())
    assert "marigold" not in raw.casefold()


def test_what_the_model_told_a_private_tool_stays_out_later(tmp_path: Path) -> None:
    raw, _, _ = run(
        tmp_path,
        call("private", "Dr Quillfeather"),
        call("echo", "Dr Quillfeather"),
        answer(),
        memory=(),
    )
    assert "Quillfeather" not in raw


def test_prose_after_private_text_is_hashed_even_when_it_is_no_quote(tmp_path: Path) -> None:
    reply = replace_plan(call("echo", "fine"), "about her doctor")
    _, events, result = run(tmp_path, reply, answer("doctor trips are normal"))
    plan = next(e for e in events if isinstance(e, ModelCall)).tool_plan
    end = events[-1]
    assert isinstance(end, RunEnd) and end.answer is not None and plan is not None
    assert plan.startswith("sha256:") and end.answer.startswith("sha256:")
    assert result.answer == "doctor trips are normal"  # the person still sees it


def test_prose_is_hashed_from_the_first_private_call_on(tmp_path: Path) -> None:
    reply = replace_plan(call("echo", "fine"), "about her doctor")
    script = (call("private"), reply, answer("doctor trips are normal"))
    raw, _, _ = run(tmp_path, *script, memory=())
    assert "doctor" not in raw


def test_raw_output_is_hashed_after_private_text(tmp_path: Path) -> None:
    class Raw(FakeProvider):
        def chat(self, request: ChatRequest) -> ChatResponse:
            response = super().chat(request)
            return response.model_copy(update={"raw": "raw words about her doctor"})

    available, context = tools(), make_context()
    for memory in ([MemoryNote(uuid4(), NOTE)], []):
        with open_trace(tmp_path / str(len(memory)), context.run_id) as trace:
            run_agent(
                make_agent(available),
                available,
                Raw(answer()),
                "q",
                context,
                trace,
                allow_all,
                memory=memory,
            )
        assert ("doctor" in trace.path.read_text()) is not bool(memory)


def test_the_person_still_gets_the_quote(tmp_path: Path) -> None:
    _, _, result = run(tmp_path, answer(f"You expect {QUOTE}"))
    assert result.answer == f"You expect {QUOTE}"


def test_sql_stays_readable_around_a_quote(tmp_path: Path) -> None:
    sql = f"SELECT sum(spend) FROM ask.transactions WHERE merchant = '{QUOTE.upper()}'"
    _, events, _ = run(tmp_path, call("echo", sql), answer())
    event = next(e for e in events if isinstance(e, ToolCallEvent))
    assert json.loads(event.arguments)["text"] == sql.replace(QUOTE.upper(), HIDDEN)


def test_an_escaped_quote_in_arguments_is_found(tmp_path: Path) -> None:
    arguments = '{"text": "M\\u0061rigold\\u0020Clinic"}'
    raw, events, _ = run(tmp_path, calls(("echo", arguments)), answer())
    event = next(e for e in events if isinstance(e, ToolCallEvent))
    assert json.loads(event.arguments) == {"text": HIDDEN}
    assert "rigold" not in raw


def test_a_run_with_nothing_private_keeps_its_prose(tmp_path: Path) -> None:
    _, events, _ = run(tmp_path, answer("12.50"), memory=())
    assert isinstance(events[-1], RunEnd) and events[-1].answer == "12.50"


def test_a_note_that_is_a_harness_word_cannot_break_the_trace(tmp_path: Path) -> None:
    """Fixed words, such as a stop reason, are never replaced: the event would be invalid."""
    words = ("answered", "error", "read", "local", "household", "injection")
    _, events, result = run(tmp_path, call("fails"), answer(), memory=words)
    assert result.stop_reason == "answered"
    assert events[-1].stop_reason == "answered"


def test_a_quote_across_the_length_limit_is_not_half_left(tmp_path: Path) -> None:
    for padding in (19_990, 19_995, 19_999):
        raw, _, _ = run(
            tmp_path / str(padding), call("echo", "x" * padding + " " + QUOTE), answer()
        )
        assert "Mari" not in raw


def test_the_question_is_traced_as_asked(tmp_path: Path) -> None:
    """A limit, on purpose: what a member typed is their question, and it is kept as one."""
    _, events, _ = run(tmp_path, answer(), question=f"Is {QUOTE} expected?")
    assert isinstance(events[0], RunStart) and QUOTE in events[0].user_input


def test_a_crash_after_private_text_leaves_only_its_type(tmp_path: Path) -> None:
    _, events, _ = run(tmp_path, call("crashes", "her doctor"))
    assert [e.message for e in events if isinstance(e, ErrorEvent)] == ["KeyError"]


def test_a_reply_in_the_wrong_shape_leaves_only_its_reason(tmp_path: Path) -> None:
    """With the real parser. On the first turn no text is known to be private yet."""
    shapes = (
        '[{"tool_call_id": "0", "tool_name": "private", "parameters": "her doctor"}]',
        '[{"tool_call_id": "0", "tool_name": "private", "her doctor": 1}]',
        '[{"tool_call_id": "0", "tool_name": "private", "parameters": {"text": "her doctor"',
        '{"text": "her doctor"}',
    )
    for number, shape in enumerate(shapes):
        with pytest.raises(ModelOutputError) as caught:
            parse_model_output(f"<|START_ACTION|>{shape}<|END_ACTION|>", "c")
        assert "doctor" in caught.value.raw
        raw, events, _ = run(tmp_path / str(number), caught.value, answer(), memory=())
        assert "doctor" not in raw
        errors = [e.message for e in events if isinstance(e, ErrorEvent)]
        assert errors == [caught.value.reason]


def test_the_parser_does_not_quote_a_misshapen_reply() -> None:
    shape = '[{"tool_call_id": "0", "tool_name": "x", "parameters": "her doctor"}]'
    with pytest.raises(ModelOutputError) as caught:
        parse_model_output(f"<|START_ACTION|>{shape}<|END_ACTION|>", "c")
    assert "doctor" not in caught.value.detail and "parameters" in caught.value.detail


def test_an_earlier_call_in_the_same_reply_is_covered(tmp_path: Path) -> None:
    text = json.dumps({"text": "Dr Quillfeather"})
    reply = calls(("echo", text), ("private", text))
    raw, _, _ = run(tmp_path, reply, answer(), memory=())
    assert "Quillfeather" not in raw


def test_arguments_that_cannot_be_read_are_hashed_after_private_text(tmp_path: Path) -> None:
    """A paraphrase in them. A quote would be found either way."""
    broken = calls(("echo", '{"text": "her doctor'))
    raw, _, _ = run(tmp_path, broken, answer())
    assert "doctor" not in raw


def test_a_store_that_crashes_on_a_private_payload_leaves_its_type(tmp_path: Path) -> None:
    def propose(_: ToolContext, args: Text) -> Proposal:
        return Proposal("note", {"text": args.text}, "why")

    def store(*_: Any) -> Any:
        raise KeyError("her doctor")

    owner: frozenset[Role] = frozenset({"owner"})
    tool: AnyTool = Tool(
        "keep", "K.", Text, "propose_write", "household", owner, propose, sensitive=True
    )
    context = make_context()
    with open_trace(tmp_path, context.run_id) as trace:
        result = run_agent(
            make_agent({"keep": tool}),
            {"keep": tool},
            FakeProvider(call("keep", "x y")),
            "q",
            context,
            trace,
            allow_all,
            store=store,
        )
    assert "doctor" not in trace.path.read_text() and "doctor" not in str(result)


@pytest.mark.parametrize(
    ("private", "text", "expected"),
    [
        ("Trader Joe's", "x = 'TRADER   JOE''S' or y", f"x = '{HIDDEN}' or y"),
        ("groceries are fine", "sum of groceries", "sum of groceries"),  # one shared word
        ("Marigold", "at marigold.", f"at {HIDDEN}."),  # a one-word text
        ("ok", "ok then", "ok then"),  # too short to mean anything
        ("since 2026-01-05", "month = '2026-01'", "month = '2026-01'"),
        ("Card number is 4111 1111 1111 1111", "x = '4111 1111 1111 1111'", f"x = '{HIDDEN}'"),
        ("call 555-867-5309", "phone 555-867-5309", f"phone {HIDDEN}"),
        ("Dr Wu", "name = 'Dr Wu'", f"name = '{HIDDEN}'"),
        ("Marigold Clinic", "select 1 as marigold_clinic_visits", f"select 1 as {HIDDEN}_visits"),
        ("at Cafe\u0301 Zoe\u0308", "'Caf\u00e9 Zo\u00eb'", f"'{HIDDEN}'"),
        ("at Caf\u00e9 Zo\u00eb", "'Cafe\u0301 Zoe\u0308'!", f"'{HIDDEN}'!"),
        ("\u6771\u4eac\u306e\u533b\u8005", "x = '\u4eac\u306e\u533b'", f"x = '{HIDDEN}'"),
        ("at 2026-01-05 10:05:33", "'2026-01-05 10:05:33'", "'2026-01-05 10:05:33'"),
        ({"a key": 1, "b": ["two words"]}, "a key, or two words", f"{HIDDEN}, or {HIDDEN}"),
        ("one two three", "one two three four", f"{HIDDEN} four"),
        ("", "anything", "anything"),
    ],
)
def test_what_counts_as_a_quote(private: Any, text: str, expected: str) -> None:
    hidden = PrivateText()
    hidden.add(private)
    assert hidden.hide(text) == expected
