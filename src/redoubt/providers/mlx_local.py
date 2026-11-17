"""Command R7B on MLX: the local route. The recipe is the one measured in docs/spikes/r7b.md.

mlx_lm is imported only when the model loads, so this module imports on Linux (CI, pyright)
where MLX does not exist. Translation to and from the template is in r7b_template.py.
"""

import os
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from redoubt.messages import ToolMessage
from redoubt.providers.base import ChatRequest, ChatResponse, ProviderError, Route, Usage
from redoubt.providers.r7b_template import ACTION, parse_model_output, v2_to_template

DEFAULT_MODEL_DIR = Path.home() / ".redoubt" / "models" / "c4ai-command-r7b-12-2024-4bit"


def model_dir() -> Path:
    return Path(os.environ.get("REDOUBT_MODEL_DIR", DEFAULT_MODEL_DIR))


class MlxLocalProvider:
    """Loads the model once, at construction. Raises ProviderError if it cannot."""

    name = "mlx_r7b"
    route: Route = "local"

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or model_dir()
        if not (self.directory / "config.json").exists():
            raise ProviderError(
                f"no model at {self.directory}. Download it (docs/spikes/r7b.md) "
                "or set REDOUBT_MODEL_DIR"
            )
        try:
            from mlx_lm import load  # pyright: ignore[reportMissingImports, reportUnknownVariableType]
        except ImportError as error:
            raise ProviderError(f"mlx_lm is not installed: {error}") from None
        try:
            loaded: Any = load(str(self.directory))  # pyright: ignore[reportUnknownVariableType]
        except Exception as error:
            raise ProviderError(f"the model failed to load: {type(error).__name__}") from None
        self._model: Any = loaded[0]
        self._tokenizer: Any = loaded[1]

    def chat(self, request: ChatRequest) -> ChatResponse:
        from mlx_lm import stream_generate  # pyright: ignore[reportMissingImports, reportUnknownVariableType]
        from mlx_lm.sample_utils import make_sampler  # pyright: ignore[reportMissingImports, reportUnknownVariableType]

        template = v2_to_template(request.messages, request.tools)
        prompt: str = self._tokenizer.apply_chat_template(
            template.messages,
            tools=template.tools,
            chat_template="tool_use",
            add_generation_prompt=True,
            tokenize=False,
        )
        # The spike's recipe: prefill START_ACTION so the first reply is a tool call. Once a tool
        # result is in, the model answers freely, so it can reply in text.
        answering = bool(request.messages) and isinstance(request.messages[-1], ToolMessage)
        prefill = "" if answering else ACTION[0]
        started = time.perf_counter()
        text = ""
        last: Any = None
        try:
            for response in stream_generate(  # pyright: ignore[reportUnknownVariableType]
                self._model,
                self._tokenizer,
                prompt + prefill,
                max_tokens=request.max_tokens,
                sampler=make_sampler(temp=0.0),  # temperature 0, as measured
            ):
                text += response.text  # pyright: ignore[reportUnknownMemberType]
                last = response
        except Exception as error:
            raise ProviderError(f"generation failed: {type(error).__name__}") from None
        latency_ms = int((time.perf_counter() - started) * 1000)
        raw = prefill + text
        message = parse_model_output(raw, f"call_{uuid4().hex[:8]}")
        usage = Usage(
            tokens_in=int(last.prompt_tokens) if last is not None else 0,
            tokens_out=int(last.generation_tokens) if last is not None else 0,
        )
        return ChatResponse(message=message, usage=usage, latency_ms=latency_ms, raw=raw)
