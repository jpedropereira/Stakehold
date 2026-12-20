"""The AgentClient Protocol and the typed values it returns (PD-25).

The base.py Protocol + http_client.py split auth_client and portfolio_client use, so routes can be
tested against a fake with no live agent, and http_client.py stays the only place that knows
agent's status codes and wire format.

The events mirror agent's `AgentEvent`s (agent/runtime/events.py), carrying only the fields web
renders: usage, cost, model and call ids stay server-side. `action_proposed` has no class here:
it's stage 2, nothing emits it in v1, and the parser skips it (chat-ui.md, "Action proposals").
"""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

# agent's consent policies (agent/docs/architecture.md, "Consent and model routing").
Policy = Literal["off", "local_only", "cloud_allowed"]
POLICIES: tuple[Policy, ...] = ("off", "local_only", "cloud_allowed")


@dataclass(frozen=True)
class ConsentState:
    """The user's AI-processing consent in force. A user who never chose is `off`, with no
    version or time."""

    policy: Policy
    text_version: str | None
    set_at: datetime | None


@dataclass(frozen=True)
class ModelOption:
    id: str
    input_usd_per_million: Decimal
    output_usd_per_million: Decimal


@dataclass(frozen=True)
class ModelPreferenceState:
    preferred_model_id: str | None
    default_model_id: str
    options: tuple[ModelOption, ...]


@dataclass(frozen=True)
class Conversation:
    id: str
    title: str | None = None


@dataclass(frozen=True)
class Turn:
    """One user message and agent's record of the run that answered it, oldest first.

    `status` is None when no run was recorded for the message; `reply` is the answer's text so
    far, and `incomplete` marks one that stopped early (a length stop, an abort, a failure)."""

    text: str
    status: Literal["running", "completed", "failed"] | None
    outcome: str | None
    reply: str | None
    incomplete: bool


@dataclass(frozen=True)
class ConversationDetail:
    id: str
    turns: tuple[Turn, ...]


@dataclass(frozen=True)
class RunStarted:
    run_id: int


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolStarted:
    name: str
    preloaded: bool


@dataclass(frozen=True)
class ToolFinished:
    name: str
    preloaded: bool
    status: str  # "ok" | "error" | "refused"


@dataclass(frozen=True)
class RunCompleted:
    incomplete: bool = False


@dataclass(frozen=True)
class BudgetExceeded:
    budget: str


@dataclass(frozen=True)
class RunFailed:
    reason: str


@dataclass(frozen=True)
class ConsentRequired:
    pass


@dataclass(frozen=True)
class NoPermittedModel:
    policy: str


@dataclass(frozen=True)
class ModelUnavailable:
    pass


@dataclass(frozen=True)
class ProviderConsentRequired:
    pass


AgentEvent = (
    RunStarted
    | TextDelta
    | ToolStarted
    | ToolFinished
    | RunCompleted
    | BudgetExceeded
    | RunFailed
    | ConsentRequired
    | NoPermittedModel
    | ModelUnavailable
    | ProviderConsentRequired
)

# A run ends with exactly one of these; a consent refusal is sent alone, in place of a run.
TERMINAL_EVENTS = (
    RunCompleted,
    BudgetExceeded,
    RunFailed,
    ConsentRequired,
    NoPermittedModel,
    ModelUnavailable,
    ProviderConsentRequired,
)


class AgentClient(Protocol):
    """agent's chat and settings API. Every call carries the delegated token for the user it
    acts for: agent takes the user's identity from the token's subject and from nothing else."""

    # Whether this deployment has an agent at all, known without a call or a token.
    configured: bool

    async def list_conversations(self, *, token: str) -> list[Conversation]:
        """Newest first, by last activity."""
        ...

    async def get_conversation(self, *, token: str, conversation_id: str) -> ConversationDetail: ...

    async def create_conversation(self, *, token: str) -> Conversation: ...

    def stream_message(
        self,
        *,
        token: str,
        conversation_id: str,
        text: str,
        page_context: dict[str, Any] | None,
    ) -> AbstractAsyncContextManager[AsyncIterator[AgentEvent]]:
        """Send a message and read the answer's events as they arrive.

        Entering the context raises AgentUnavailable, ConversationNotFound or RunActive when no
        answer began; iterating raises StreamInterrupted when one began and broke. Leaving the
        context early closes the stream, which agent records as an aborted run."""
        ...

    async def get_reply_language(self, *, token: str) -> str: ...

    async def set_reply_language(self, *, token: str, language: str) -> None: ...

    async def get_consent(self, *, token: str) -> ConsentState: ...

    async def set_consent(
        self, *, token: str, policy: Policy, text_version: str
    ) -> ConsentState: ...

    async def get_model_preference(self, *, token: str) -> ModelPreferenceState: ...

    async def set_model_preference(
        self, *, token: str, model_id: str | None
    ) -> ModelPreferenceState: ...
