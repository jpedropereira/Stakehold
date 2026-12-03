"""HttpAgentClient's consent calls (PD-26). Its own file: test_agent_client.py covers the chat."""

import json
from datetime import UTC, datetime

import httpx
import pytest
from web.agent_client.base import ConsentState
from web.agent_client.errors import AgentNotConfigured, AgentUnavailable
from web.agent_client.http_client import HttpAgentClient
from web.agent_client.unconfigured import UnconfiguredAgentClient

pytestmark = pytest.mark.anyio

INTERNAL_SECRET = "agent-secret"  # pragma: allowlist secret
TOKEN = "jwt-abc"
CHOSEN = {"policy": "cloud_allowed", "text_version": "v", "set_at": "2026-12-02T10:00:00Z"}


def _client(handler) -> HttpAgentClient:
    http_client = httpx.AsyncClient(
        base_url="http://agent.internal", transport=httpx.MockTransport(handler)
    )
    return HttpAgentClient(http_client, INTERNAL_SECRET, stream_timeout_seconds=150.0)


async def test_get_consent_sends_both_credentials_and_parses_the_choice():
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json=CHOSEN)

    state = await _client(handler).get_consent(token=TOKEN)

    assert (sent[0].method, sent[0].url.path) == ("GET", "/consent")
    assert sent[0].headers["x-internal-secret"] == INTERNAL_SECRET
    assert sent[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert state == ConsentState("cloud_allowed", "v", datetime(2026, 12, 2, 10, tzinfo=UTC))


async def test_get_consent_for_a_user_who_never_chose():
    body = {"policy": "off", "text_version": None, "set_at": None}

    state = await _client(lambda r: httpx.Response(200, json=body)).get_consent(token=TOKEN)

    assert state == ConsentState("off", None, None)


async def test_set_consent_puts_the_choice_and_its_text_version():
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json=CHOSEN)

    await _client(handler).set_consent(token=TOKEN, policy="cloud_allowed", text_version="v")

    assert (sent[0].method, sent[0].url.path) == ("PUT", "/consent")
    assert sent[0].headers["x-internal-secret"] == INTERNAL_SECRET
    assert sent[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert json.loads(sent[0].content) == {"policy": "cloud_allowed", "text_version": "v"}


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, json={"detail": "no"}),
        httpx.Response(422),
        httpx.Response(503),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={**CHOSEN, "policy": "everything"}),
        httpx.Response(200, json={**CHOSEN, "policy": ["off"]}),
        httpx.Response(200, json={**CHOSEN, "text_version": 1}),
        httpx.Response(200, json={**CHOSEN, "set_at": "yesterday"}),
    ],
)
async def test_a_refusal_or_unreadable_answer_is_unavailable(response):
    client = _client(lambda r: response)

    with pytest.raises(AgentUnavailable):
        await client.get_consent(token=TOKEN)
    with pytest.raises(AgentUnavailable):
        await client.set_consent(token=TOKEN, policy="off", text_version="v")


async def test_a_transport_error_is_unavailable_and_never_names_the_token():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(AgentUnavailable) as raised:
        await _client(handler).get_consent(token=TOKEN)

    assert TOKEN not in str(raised.value)


async def test_without_agent_both_calls_say_it_is_not_configured():
    client = UnconfiguredAgentClient()

    with pytest.raises(AgentNotConfigured):
        await client.get_consent(token=TOKEN)
    with pytest.raises(AgentNotConfigured):
        await client.set_consent(token=TOKEN, policy="off", text_version="v")


async def test_each_client_says_whether_agent_is_configured():
    assert _client(lambda r: httpx.Response(200)).configured is True
    assert UnconfiguredAgentClient().configured is False
