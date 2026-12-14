"""The AgentClient web uses when WEB_AGENT_API_URL or WEB_AGENT_INTERNAL_SECRET is unset.

Pedro is optional to a deployment: without agent, every page works and the chat panel says
Pedro is unavailable, the same state as agent being down (chat-ui.md, "Unavailable"). Settings
being optional also keeps web starting in an environment set up before agent existed.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from web.agent_client.base import (
    AgentEvent,
    ConsentState,
    Conversation,
    ConversationDetail,
    ModelPreferenceState,
    Policy,
)
from web.agent_client.errors import AgentNotConfigured

_REASON = "agent is not configured (WEB_AGENT_API_URL / WEB_AGENT_INTERNAL_SECRET unset)"


class UnconfiguredAgentClient:
    configured = False

    async def list_conversations(self, *, token: str) -> list[Conversation]:
        raise AgentNotConfigured(_REASON)

    async def get_conversation(self, *, token: str, conversation_id: str) -> ConversationDetail:
        raise AgentNotConfigured(_REASON)

    async def create_conversation(self, *, token: str) -> Conversation:
        raise AgentNotConfigured(_REASON)

    @asynccontextmanager
    async def stream_message(
        self,
        *,
        token: str,
        conversation_id: str,
        text: str,
        page_context: dict[str, Any] | None,
    ) -> AsyncIterator[AsyncIterator[AgentEvent]]:
        raise AgentNotConfigured(_REASON)
        yield  # pragma: no cover -- makes this a generator, as asynccontextmanager needs

    async def get_reply_language(self, *, token: str) -> str:
        raise AgentNotConfigured(_REASON)

    async def set_reply_language(self, *, token: str, language: str) -> None:
        raise AgentNotConfigured(_REASON)

    async def get_consent(self, *, token: str) -> ConsentState:
        raise AgentNotConfigured(_REASON)

    async def set_consent(self, *, token: str, policy: Policy, text_version: str) -> ConsentState:
        raise AgentNotConfigured(_REASON)

    async def get_model_preference(self, *, token: str) -> ModelPreferenceState:
        raise AgentNotConfigured(_REASON)

    async def set_model_preference(
        self, *, token: str, model_id: str | None
    ) -> ModelPreferenceState:
        raise AgentNotConfigured(_REASON)
