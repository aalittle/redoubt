"""The one kind of `exec` tool: run a program that the model wrote, on data the pack hands over.

The pack says what the snapshot is. It can't say how the program runs: that is sandbox.py.
"""

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from redoubt.sandbox import (
    SandboxLimits,
    SandboxResult,
    SandboxUnavailable,
    run_python,
)
from redoubt.tools import Role, Tool, ToolContext, ToolError, ToolResult

MAX_OUTPUT_CHARS = 4_000  # what goes back to the model


class ProgramArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(description="A Python program that prints its answer", max_length=8_000)


def code_tool(
    name: str,
    description: str,
    snapshot: Callable[[ToolContext], bytes],
    roles: frozenset[Role] = frozenset({"owner", "viewer"}),
    prelude: str = "",
) -> Tool[Any]:
    """`snapshot` gives the bytes the program may read. It must hold only what this member may
    see, because the program can print any of it. `prelude` is the pack's own code, run first in the
    same sandbox, such as to read the snapshot into a variable."""

    def handler(context: ToolContext, arguments: ProgramArgs) -> ToolResult:
        data = snapshot(context)
        seconds = min(SandboxLimits().seconds, context.seconds_left())
        if seconds < 1:
            raise ToolError("no time is left to run a program", blocked="limit")
        try:
            result = run_python(
                f"{prelude}\n{arguments.code}", data, SandboxLimits(seconds=seconds)
            )
        except SandboxUnavailable as error:
            raise ToolError(str(error), blocked="sandbox") from None
        return _to_tool_result(result)

    return Tool(
        name=name,
        description=description,
        args_model=ProgramArgs,
        effect="exec",
        scope="household",
        roles=roles,
        handler=handler,
    )


def _to_tool_result(result: SandboxResult) -> ToolResult:
    if result.refused:
        raise ToolError(f"the sandbox refused it: {result.error}", blocked="sandbox")
    if result.ended == "failed":
        raise ToolError(f"the program failed: {result.error}")
    if result.ended != "finished":
        raise ToolError(result.error, blocked="limit")
    if not result.output.strip():
        raise ToolError("the program printed nothing; print the answer")
    shown = result.output[:MAX_OUTPUT_CHARS]
    cut = len(shown) < len(result.output)
    data: dict[str, Any] = {"output": shown}
    if cut:
        data["note"] = f"only the first {MAX_OUTPUT_CHARS} characters are shown"
    return ToolResult(data=data, summary="ran a program in the sandbox", truncated=cut)
