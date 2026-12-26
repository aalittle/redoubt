"""Command R7B on this Mac, through mlx-lm. See docs/technical-design.md section 4.

The provider does three things: render the Chat v2 conversation with the translator, generate
text, and parse the text strictly. Rendering and parsing live in r7b_template.py and import no
MLX. Generation sits behind the small `Backend` protocol, so tests use a fake and never load the
4.5 GB model, and so this module still imports on Linux, where MLX does not exist.
"""

import importlib
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from redoubt.providers.base import (
    ChatRequest,
    ChatResponse,
    ModelOutputError,
    ProviderError,
    Route,
    Usage,
)
from redoubt.providers.r7b_template import TranslationError, parse_model_output, v2_to_template

DEFAULT_MODEL_DIR = Path.home() / ".redoubt" / "models" / "c4ai-command-r7b-12-2024-4bit"


@dataclass(frozen=True)
class Step:
    """One generated piece of text, with the running token counts."""

    text: str
    tokens_in: int
    tokens_out: int


class Backend(Protocol):
    """The part that touches MLX. `generate` yields text as the model produces it."""

    def render(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> str: ...

    def generate(
        self, prompt: str, *, max_tokens: int, temperature: float, seed: int | None
    ) -> Iterator[Step]: ...


class _MlxBackend:
    """The real backend. Imports MLX only when built, so Linux never tries."""

    def __init__(self, model_dir: Path) -> None:
        try:
            # importlib rather than `import`: MLX is absent on Linux, and this way the type checker
            # treats it as Any there and here alike, instead of failing on the missing module.
            self._mlx: Any = importlib.import_module("mlx.core")
            self._mlx_lm: Any = importlib.import_module("mlx_lm")
            self._sampling: Any = importlib.import_module("mlx_lm.sample_utils")
        except ImportError as error:  # Linux, or an Intel Mac
            raise ProviderError(f"mlx-lm is not available on this machine: {error}") from None
        if not (model_dir / "config.json").is_file():
            raise ProviderError(
                f"no model at {model_dir}. Download Command R7B 4-bit into ~/.redoubt/models/ "
                "with scripts/prepare.sh"
            )
        try:
            loaded: Any = self._mlx_lm.load(str(model_dir))
        except Exception as error:  # out of memory, corrupt weights: say so, don't crash
            raise ProviderError(f"could not load the model: {type(error).__name__}") from None
        self._model: Any = loaded[0]
        self._tokenizer: Any = loaded[1]

    def render(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> str:
        # Always the tool_use template, with or without tools, so every prompt has one shape.
        prompt: str = self._tokenizer.apply_chat_template(
            messages,
            tools=tools or None,
            chat_template="tool_use",
            add_generation_prompt=True,
            tokenize=False,
        )
        return prompt

    def generate(
        self, prompt: str, *, max_tokens: int, temperature: float, seed: int | None
    ) -> Iterator[Step]:
        if seed is not None:
            self._mlx.random.seed(seed)
        responses: Iterator[Any] = self._mlx_lm.stream_generate(
            self._model,
            self._tokenizer,
            prompt,
            max_tokens=max_tokens,
            sampler=self._sampling.make_sampler(temp=temperature),
        )
        for response in responses:
            yield Step(response.text, response.prompt_tokens, response.generation_tokens)


class MlxProvider:
    """A `ModelProvider` for the local route.

    The model loads on the first call, not at construction, so commands that never ask the model
    anything stay fast. One lock covers loading and generating: MLX streams belong to one thread,
    and there is one model in memory, so calls take turns rather than run side by side.
    """

    name = "mlx:command-r7b-4bit"
    route: Route = "local"

    def __init__(
        self,
        model_dir: Path = DEFAULT_MODEL_DIR,
        *,
        backend_factory: Callable[[Path], Backend] = _MlxBackend,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._model_dir = model_dir
        self._backend_factory = backend_factory
        self._backend: Backend | None = None
        self._failed: str | None = None  # why it did not load, the last time it was tried
        self._clock = clock
        self._lock = threading.Lock()

    def chat(self, request: ChatRequest) -> ChatResponse:
        try:
            template = v2_to_template(request.messages, request.tools)
        except TranslationError as error:
            # The conversation itself is malformed: a harness bug, not something the model did.
            raise ProviderError(f"cannot render the conversation: {error}") from None

        with self._lock:
            backend = self._load()
            prompt = backend.render(template.messages, template.tools)
            started = self._clock()
            raw, tokens_in, tokens_out = self._generate(backend, prompt, request, started)
            latency_ms = int((self._clock() - started) * 1000)

        # A fresh prefix per call, so call ids never repeat within a run. The model's own ids are
        # ignored. Raises ModelOutputError, which the loop's one-repair rule handles.
        usage = Usage(tokens_in=tokens_in, tokens_out=tokens_out)
        try:
            message = parse_model_output(raw, f"call_{uuid4().hex[:12]}")
        except ModelOutputError as error:
            error.usage = usage
            raise
        return ChatResponse(
            message=message,
            usage=usage,
            latency_ms=latency_ms,
            raw=raw,
        )

    def missing(self) -> str | None:
        """Why this model can't be asked, as far as is known without loading it. None if it can."""
        if self._backend is not None:
            return None
        if not (self._model_dir / "config.json").is_file():
            return "it has not been downloaded"
        return self._failed

    def _load(self) -> Backend:
        if self._backend is None:
            try:
                self._backend = self._backend_factory(self._model_dir)
            except ProviderError as error:
                self._failed = str(error)
                raise
            self._failed = None
        return self._backend

    def _generate(
        self, backend: Backend, prompt: str, request: ChatRequest, started: float
    ) -> tuple[str, int, int]:
        """Collect the model's text, stopping if the run's time runs out.

        MLX cannot be interrupted mid-token, so the check happens between tokens. A token takes
        about 50 ms, so a run overshoots its deadline by about that much.
        """
        pieces: list[str] = []
        tokens_in = tokens_out = 0
        try:
            for step in backend.generate(
                prompt,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
                seed=request.seed,
            ):
                pieces.append(step.text)
                tokens_in, tokens_out = step.tokens_in, step.tokens_out
                timeout = request.timeout_seconds
                if timeout is not None and self._clock() - started > timeout:
                    error = ProviderError(f"the model ran past the {timeout:.0f} s time limit")
                    error.usage = Usage(tokens_in=tokens_in, tokens_out=tokens_out)
                    raise error
        except ProviderError:
            raise
        except Exception as error:  # Metal out of memory and the like
            failed = ProviderError(f"generation failed: {type(error).__name__}")
            failed.usage = Usage(tokens_in=tokens_in, tokens_out=tokens_out)
            raise failed from None
        return "".join(pieces), tokens_in, tokens_out
