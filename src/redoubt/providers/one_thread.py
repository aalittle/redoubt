"""A provider that does all its work on one thread of its own.

The web server runs each request on whichever worker thread is free. MLX ties a model to the thread
that loaded it, so the local model is loaded and asked on this one, however many threads ask.
"""

from concurrent.futures import ThreadPoolExecutor

from redoubt.providers.base import ChatRequest, ChatResponse, ModelProvider, Route


class OneThread:
    """The same provider, one call at a time. What it raises, the caller gets."""

    def __init__(self, provider: ModelProvider) -> None:
        self.name: str = provider.name
        self.route: Route = provider.route
        self._provider = provider
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="model")

    def chat(self, request: ChatRequest) -> ChatResponse:
        return self._thread.submit(self._provider.chat, request).result()
