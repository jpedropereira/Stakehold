"""The real AgentClient, calling agent's chat API (agent/api/routes.py, PD-22)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

import httpx
from web.agent_client.base import (
    POLICIES,
    TERMINAL_EVENTS,
    AgentEvent,
    ConsentState,
    Conversation,
    ConversationDetail,
    ModelOption,
    ModelPreferenceState,
    Policy,
    Turn,
)
from web.agent_client.errors import (
    AgentUnavailable,
    ConversationNotFound,
    RunActive,
    StreamInterrupted,
    UnsupportedModel,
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


def _conversation_path(conversation_id: str) -> str:
    """agent's path for one conversation. agent types the id as a UUID, so anything else could
    only get a 422 (which reads as "unavailable") or, with dot segments, reach another of agent's
    endpoints with this user's token. Neither is sent: no such conversation exists. The id is
    sent in its canonical form."""
    try:
        return f"/conversations/{UUID(conversation_id)}"
    except (ValueError, TypeError) as exc:
        raise ConversationNotFound() from exc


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


def _consent(body: Any) -> ConsentState:
    try:
        policy, text_version, set_at = body["policy"], body["text_version"], body["set_at"]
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
        raise AgentUnavailable(f"malformed agent consent: {exc}") from exc


_MODEL_PREFERENCE_PATH = "/pedro/model-preference"


def _model_preference(body: Any) -> ModelPreferenceState:
    try:
        preferred = body["preferred_model_id"]
        default = body["default_model_id"]
        if preferred is not None and not isinstance(preferred, str):
            raise ValueError("invalid preferred model")
        options = tuple(
            ModelOption(
                id=item["id"],
                input_usd_per_million=Decimal(item["input_usd_per_million"]),
                output_usd_per_million=Decimal(item["output_usd_per_million"]),
            )
            for item in body["options"]
        )
        if any(
            not isinstance(option.id, str)
            or not option.input_usd_per_million.is_finite()
            or not option.output_usd_per_million.is_finite()
            for option in options
        ):
            raise ValueError("invalid model option")
        if not isinstance(default, str) or default not in {option.id for option in options}:
            raise ValueError("invalid default model")
        return ModelPreferenceState(preferred, default, options)
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise AgentUnavailable("malformed agent model preference") from exc


class HttpAgentClient:
    """Every call sends X-Internal-Secret (agent's check that the caller is web) and the
    delegated token as a bearer (whose user it acts for), and an empty Cookie: the httpx client
    is shared by every visitor, so its cookie jar must never carry one visitor's cookie into
    another's request (HttpAuthClient explains the same guard).

    The message stream gets its own read timeout, longer than agent's 120s turn wall clock, so
    a slow answer ends with agent's own terminal event rather than web's timeout."""

    configured = True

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
        response = await self._request("GET", _conversation_path(conversation_id), token)
        if response.status_code != 200:
            _raise_for_status(response)
        body = _json(response)
        conversation = _conversation(body)
        turns = body.get("turns")
        if not isinstance(turns, list):
            raise AgentUnavailable("malformed agent response: turns is not a list")
        return ConversationDetail(id=conversation.id, turns=tuple(_turn(t) for t in turns))

    async def get_reply_language(self, *, token: str) -> str:
        return await self._reply_language("GET", token)

    async def set_reply_language(self, *, token: str, language: str) -> None:
        stored = await self._reply_language("PUT", token, json={"reply_language": language})
        if stored != language:
            raise AgentUnavailable("agent returned a different reply language")

    async def _reply_language(self, method: str, token: str, **kwargs) -> str:
        response = await self._request(method, "/settings/reply-language", token, **kwargs)
        if response.status_code != 200:
            _raise_for_status(response)
        body = _json(response)
        language = body.get("reply_language") if isinstance(body, dict) else None
        if language not in ("en", "pt"):
            raise AgentUnavailable("malformed agent reply language")
        return language

    async def get_consent(self, *, token: str) -> ConsentState:
        response = await self._request("GET", "/consent", token)
        if response.status_code != 200:
            _raise_for_status(response)
        return _consent(_json(response))

    async def set_consent(self, *, token: str, policy: Policy, text_version: str) -> ConsentState:
        body = {"policy": policy, "text_version": text_version}
        response = await self._request("PUT", "/consent", token, json=body)
        if response.status_code != 200:
            _raise_for_status(response)
        return _consent(_json(response))

    async def get_model_preference(self, *, token: str) -> ModelPreferenceState:
        response = await self._request("GET", _MODEL_PREFERENCE_PATH, token)
        if response.status_code != 200:
            _raise_for_status(response)
        return _model_preference(_json(response))

    async def set_model_preference(
        self, *, token: str, model_id: str | None
    ) -> ModelPreferenceState:
        response = await self._request(
            "PUT", _MODEL_PREFERENCE_PATH, token, json={"model_id": model_id}
        )
        if response.status_code == 422 and _detail(response) == "unsupported_model":
            raise UnsupportedModel()
        if response.status_code != 200:
            _raise_for_status(response)
        state = _model_preference(_json(response))
        if state.preferred_model_id != model_id:
            raise AgentUnavailable("agent did not confirm the requested model preference")
        return state

    @asynccontextmanager
    async def stream_message(
        self,
        *,
        token: str,
        conversation_id: str,
        text: str,
        page_context: dict[str, Any] | None,
    ) -> AsyncIterator[AsyncIterator[AgentEvent]]:
        path = f"{_conversation_path(conversation_id)}/messages"
        body: dict[str, Any] = {"text": text}
        if page_context is not None:
            body["page_context"] = page_context
        request = self._client.build_request(
            "POST",
            path,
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
                try:
                    await response.aread()
                except httpx.HTTPError as exc:
                    raise AgentUnavailable(
                        f"unexpected agent response {response.status_code}: {exc}"
                    ) from exc
                _raise_for_status(response)
            yield self._events(response)
        finally:
            # Closing the response closes the connection, which agent reads as the client gone
            # and records the run as aborted (agent/api/turns.py).
            await response.aclose()

    async def _events(self, response: httpx.Response) -> AsyncIterator[AgentEvent]:
        """The run's events, ending at its terminal event. Nothing after that is read: the run is
        over, so a connection that drops before the body's end doesn't make a finished answer
        look interrupted."""
        try:
            async for event_type, data in frames(response.aiter_lines()):
                event = parse_event(event_type, data)
                if event is None:
                    continue
                yield event
                if isinstance(event, TERMINAL_EVENTS):
                    return
        except httpx.HTTPError as exc:
            raise StreamInterrupted(str(exc)) from exc
        except ValueError as exc:
            raise StreamInterrupted(f"unreadable agent event: {exc}") from exc
        raise StreamInterrupted("agent's stream ended without a terminal event")
