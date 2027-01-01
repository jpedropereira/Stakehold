"""The `ChatModel` port: the one interface the runner calls a model through."""

from collections.abc import AsyncIterator
from typing import Protocol

from agent.models.types import ModelCapabilities, ModelEvent, ModelRequest


class ChatModel(Protocol):
    @property
    def capabilities(self) -> ModelCapabilities: ...

    def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Stream one logical model call. See `UsageReport` for how attempts are reported."""
        ...


class ModelError(Exception):
    """A model call that failed after the adapter's retries.

    It carries a short code and the provider's HTTP status, never the provider's message: a
    provider error message can echo part of the request, and the request holds portfolio data.
    """

    def __init__(self, code: str, status: int | None = None) -> None:
        super().__init__(code if status is None else f"{code} (status {status})")
        self.code = code
        self.status = status


class ProviderUnavailable(ModelError):
    """The provider couldn't be reached or kept failing transiently. There's no fallback to another
    provider (docs/architecture.md, "No automatic cross-provider fallback")."""


class ModelCallFailed(ModelError):
    """The provider refused the request for a reason a retry won't fix."""
