"""The AgentClient Protocol, split from http_client.py as auth_client and portfolio_client are, so
routes can be tested against a fake with no agent running.

Every call takes the user's delegated token, minted by auth for this request
(AuthClient.delegate_token). agent takes the user from the token alone, so no call has a user id.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

# agent's policies (agent/docs/architecture.md, "Consent and model routing").
Policy = Literal["off", "local_only", "cloud_allowed"]
POLICIES: tuple[Policy, ...] = ("off", "local_only", "cloud_allowed")


@dataclass(frozen=True)
class ConsentState:
    """The user's AI-processing consent in force. A user who never chose is `off`, with no
    version or time."""

    policy: Policy
    text_version: str | None
    set_at: datetime | None


class AgentClient(Protocol):
    async def get_consent(self, *, token: str) -> ConsentState: ...

    async def set_consent(
        self, *, token: str, policy: Policy, text_version: str
    ) -> ConsentState: ...
