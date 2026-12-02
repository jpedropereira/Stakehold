"""The real AgentClient, calling agent's chat API (agent/api/routes.py, PD-22)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from web.agent_client.base import (
    TERMINAL_EVENTS,
    AgentEvent,
    Conversation,
    ConversationDetail,
    Turn,
)
from web.agent_client.errors import (
    AgentUnavailable,
    ConversationNotFound,
    RunActive,
    StreamInterrupted,
)
from web.agent_client.sse import frames, parse_event


def _detail(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body.get("detail") if isinstance(body, dict) else None


def _raise_for_status(response: httpx.Response) -> None:
    """agent's refusals. Only two are the user's situation, and each is named by its `detail`:
    a 409 can also be `unknown_persona`, a deployment fault. Everything else (401 for a drifted
    secret or a rejected token, 422 for a body web shouldn't have sent, 5xx) is agent being
    unusable from here, which the user sees as "unavailable"."""
    detail = _detail(response)
    if response.status_code == 404 and detail == "conversation_not_found":
        raise ConversationNotFound()
    if response.status_code == 409 and detail == "run_active":
        raise RunActive()
    raise AgentUnavailable(f"unexpected agent response {response.status_code}: {detail}")


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        raise AgentUnavailable(f"malformed agent response: {exc}") from exc


def _conversation(item: Any) -> Conversation:
    if not isinstance(item, dict) or not isinstance(item.get("id"), str):
        raise AgentUnavailable(f"malformed agent conversation: {item!r}")
    title = item.get("title")
    return Conversation(id=item["id"], title=title if isinstance(title, str) else None)


def _turn(item: Any) -> Turn:
    try:
        return Turn(
            text=item["text"],
            status=item["status"],
            outcome=item["outcome"],
            reply=item["reply"],
            incomplete=item["incomplete"] is True,
        )
    except (KeyError, TypeError) as exc:
        raise AgentUnavailable(f"malformed agent turn: {exc}") from exc


class HttpAgentClient:
    """Every call sends X-Internal-Secret (agent's check that the caller is web) and the
    delegated token as a bearer (whose user it acts for), and an empty Cookie: the httpx client
    is shared by every visitor, so its cookie jar must never carry one visitor's cookie into
    another's request (HttpAuthClient explains the same guard).

    The message stream gets its own read timeout, longer than agent's 120s turn wall clock, so
    a slow answer ends with agent's own terminal event rather than web's timeout."""

    def __init__(
        self, client: httpx.AsyncClient, internal_secret: str, *, stream_timeout_seconds: float
    ):
        self._client = client
        self._internal_secret = internal_secret
        self._stream_timeout = httpx.Timeout(stream_timeout_seconds, connect=client.timeout.connect)

    def _headers(self, token: str, **extra: str) -> dict[str, str]:
        return {
            "X-Internal-Secret": self._internal_secret,
            "Authorization": f"Bearer {token}",
            "Cookie": "",
            **extra,
        }

    async def _request(self, method: str, path: str, token: str, **kwargs) -> httpx.Response:
        try:
            return await self._client.request(method, path, headers=self._headers(token), **kwargs)
        except httpx.HTTPError as exc:
            raise AgentUnavailable(str(exc)) from exc

    async def list_conversations(self, *, token: str) -> list[Conversation]:
        response = await self._request("GET", "/conversations", token)
        if response.status_code != 200:
            _raise_for_status(response)
        body = _json(response)
        if not isinstance(body, list):
            raise AgentUnavailable("malformed agent response: conversations is not a list")
        return [_conversation(item) for item in body]

    async def create_conversation(self, *, token: str) -> Conversation:
        response = await self._request("POST", "/conversations", token)
        if response.status_code != 201:
            _raise_for_status(response)
        return _conversation(_json(response))

    async def get_conversation(self, *, token: str, conversation_id: str) -> ConversationDetail:
        response = await self._request("GET", f"/conversations/{conversation_id}", token)
        if response.status_code != 200:
            _raise_for_status(response)
        body = _json(response)
        conversation = _conversation(body)
        turns = body.get("turns")
        if not isinstance(turns, list):
            raise AgentUnavailable("malformed agent response: turns is not a list")
        return ConversationDetail(id=conversation.id, turns=tuple(_turn(t) for t in turns))

    @asynccontextmanager
    async def stream_message(
        self,
        *,
        token: str,
        conversation_id: str,
        text: str,
        page_context: dict[str, Any] | None,
    ) -> AsyncIterator[AsyncIterator[AgentEvent]]:
        body: dict[str, Any] = {"text": text}
        if page_context is not None:
            body["page_context"] = page_context
        request = self._client.build_request(
            "POST",
            f"/conversations/{conversation_id}/messages",
            json=body,
            headers=self._headers(token, Accept="text/event-stream"),
            timeout=self._stream_timeout,
        )
        try:
            response = await self._client.send(request, stream=True)
        except httpx.HTTPError as exc:
            raise AgentUnavailable(str(exc)) from exc
        try:
            if response.status_code != 200:
                await response.aread()
                _raise_for_status(response)
            yield self._events(response)
        finally:
            # Closing the response closes the connection, which agent reads as the client gone
            # and records the run as aborted (agent/api/turns.py).
            await response.aclose()

    async def _events(self, response: httpx.Response) -> AsyncIterator[AgentEvent]:
        ended = False
        try:
            async for event_type, data in frames(response.aiter_lines()):
                event = parse_event(event_type, data)
                if event is None:
                    continue
                yield event
                if isinstance(event, TERMINAL_EVENTS):
                    ended = True
        except httpx.HTTPError as exc:
            raise StreamInterrupted(str(exc)) from exc
        except ValueError as exc:
            raise StreamInterrupted(f"unreadable agent event: {exc}") from exc
        if not ended:
            raise StreamInterrupted("agent's stream ended without a terminal event")
