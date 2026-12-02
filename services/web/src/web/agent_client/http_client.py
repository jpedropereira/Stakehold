"""The real AgentClient, calling agent's HTTP API (agent/docs/architecture.md, "The HTTP API")."""

from datetime import datetime
from typing import Any

import httpx
from web.agent_client.base import POLICIES, ConsentState, Policy
from web.agent_client.errors import AgentRequestRejected, AgentUnavailable


class HttpAgentClient:
    """Every call sends both credentials agent asks for: `X-Internal-Secret` proves the caller is
    web, and `Authorization: Bearer <delegated token>` says which user."""

    def __init__(self, client: httpx.AsyncClient, internal_secret: str):
        self._client = client
        self._internal_secret = internal_secret

    async def _request(self, method: str, path: str, *, token: str, **kwargs) -> Any:
        headers = {"X-Internal-Secret": self._internal_secret, "Authorization": f"Bearer {token}"}
        try:
            response = await self._client.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise AgentUnavailable(f"agent unreachable: {type(exc).__name__}") from exc
        if response.status_code >= 500:
            raise AgentUnavailable(f"unexpected agent response: {response.status_code}")
        if response.status_code >= 400:
            raise AgentRequestRejected(f"agent refused {method} {path}: {response.status_code}")
        if response.status_code != 200:
            raise AgentUnavailable(f"unexpected agent response: {response.status_code}")
        try:
            return response.json()
        except ValueError as exc:
            raise AgentUnavailable("agent answered with a body that isn't JSON") from exc

    async def get_consent(self, *, token: str) -> ConsentState:
        return _consent(await self._request("GET", "/consent", token=token))

    async def set_consent(self, *, token: str, policy: Policy, text_version: str) -> ConsentState:
        body = {"policy": policy, "text_version": text_version}
        return _consent(await self._request("PUT", "/consent", token=token, json=body))


def _consent(body: Any) -> ConsentState:
    try:
        policy = body["policy"]
        text_version = body["text_version"]
        set_at = body["set_at"]
        if policy not in POLICIES:
            raise ValueError(f"unknown policy {policy!r}")
        if text_version is not None and not isinstance(text_version, str):
            raise ValueError("text_version is not a string")
        return ConsentState(
            policy=policy,
            text_version=text_version,
            set_at=None if set_at is None else datetime.fromisoformat(set_at),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise AgentUnavailable(f"malformed agent consent body: {exc}") from exc
