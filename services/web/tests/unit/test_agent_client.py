"""HttpAgentClient: the consent calls web makes to agent (PD-26). Every call carries the internal
secret and the user's delegated token, and every failure maps to one of two errors."""

from datetime import UTC, datetime

import httpx
import pytest
from web.agent_client.base import ConsentState
from web.agent_client.errors import AgentRequestRejected, AgentUnavailable
from web.agent_client.http_client import HttpAgentClient

pytestmark = pytest.mark.anyio

INTERNAL_SECRET = "agent-secret"  # pragma: allowlist secret
TOKEN = "delegated-jwt"


def _client(handler) -> HttpAgentClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(base_url="http://agent.internal", transport=transport)
    return HttpAgentClient(http_client, INTERNAL_SECRET)


async def test_get_consent_sends_both_credentials_and_parses_the_choice():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(
            200,
            json={
                "policy": "cloud_allowed",
                "text_version": "consent-v1",
                "set_at": "2026-12-02T10:00:00Z",
            },
        )

    state = await _client(handler).get_consent(token=TOKEN)

    request = captured["request"]
    assert (request.method, request.url.path) == ("GET", "/consent")
    assert request.headers["x-internal-secret"] == INTERNAL_SECRET
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert state == ConsentState(
        policy="cloud_allowed",
        text_version="consent-v1",
        set_at=datetime(2026, 12, 2, 10, 0, tzinfo=UTC),
    )


async def test_get_consent_for_a_user_who_never_chose():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"policy": "off", "text_version": None, "set_at": None})

    assert await _client(handler).get_consent(token=TOKEN) == ConsentState(
        policy="off", text_version=None, set_at=None
    )


async def test_set_consent_puts_the_choice_and_its_text_version():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(
            200,
            json={"policy": "off", "text_version": "consent-v1", "set_at": "2026-12-02T10:00:00Z"},
        )

    state = await _client(handler).set_consent(token=TOKEN, policy="off", text_version="consent-v1")

    request = captured["request"]
    assert (request.method, request.url.path) == ("PUT", "/consent")
    assert request.headers["x-internal-secret"] == INTERNAL_SECRET
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert httpx.Response(200, content=request.read()).json() == {
        "policy": "off",
        "text_version": "consent-v1",
    }
    assert state.policy == "off"


@pytest.mark.parametrize("status", [401, 403, 404, 422])
async def test_a_refused_request_raises_agent_request_rejected(status):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": "no"})

    with pytest.raises(AgentRequestRejected):
        await _client(handler).set_consent(token=TOKEN, policy="off", text_version="consent-v1")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500),
        httpx.Response(503),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"policy": "everything", "text_version": None, "set_at": None}),
        httpx.Response(200, json={"text_version": None}),
        httpx.Response(200, json={"policy": "off", "text_version": None, "set_at": "yesterday"}),
    ],
)
async def test_a_server_error_or_a_malformed_body_raises_agent_unavailable(response):
    with pytest.raises(AgentUnavailable):
        await _client(lambda request: response).get_consent(token=TOKEN)


async def test_a_connection_error_raises_agent_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(AgentUnavailable):
        await _client(handler).get_consent(token=TOKEN)


async def test_the_token_is_not_in_any_error_message():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "delegated token rejected"})

    with pytest.raises(AgentRequestRejected) as raised:
        await _client(handler).get_consent(token=TOKEN)

    assert TOKEN not in str(raised.value)
