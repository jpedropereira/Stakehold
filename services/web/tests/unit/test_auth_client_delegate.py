"""HttpAuthClient.delegate_token: the short-lived token web hands agent for one chat request
(PD-7, PD-25). Its own file: test_auth_client.py covers the session routes."""

import json

import httpx
import pytest
from web.auth_client.errors import AuthUnavailable, SessionInvalid
from web.auth_client.http_client import HttpAuthClient

pytestmark = pytest.mark.anyio

INTERNAL_SECRET = "test-secret"  # pragma: allowlist secret
COOKIE = "stakehold_session=tok"


def _client(handler) -> HttpAuthClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(base_url="http://auth.internal", transport=transport)
    return HttpAuthClient(http_client, INTERNAL_SECRET)


def _token_response(**overrides) -> httpx.Response:
    body = {"access_token": "jwt-abc", "token_type": "Bearer", "expires_in": 300}
    body.update(overrides)
    return httpx.Response(200, json=body, headers={"Cache-Control": "no-store"})


async def test_delegate_token_posts_with_the_secret_and_the_browsers_cookie():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["headers"] = request.headers
        return _token_response()

    token = await _client(handler).delegate_token(cookie_header=COOKIE)

    assert token == "jwt-abc"
    assert captured["method"] == "POST"
    assert captured["path"] == "/tokens/delegate"
    assert captured["headers"]["x-internal-secret"] == INTERNAL_SECRET
    assert captured["headers"]["cookie"] == COOKIE


async def test_delegate_token_401_for_the_session_raises_session_invalid():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "invalid or expired session"})

    with pytest.raises(SessionInvalid):
        await _client(handler).delegate_token(cookie_header=COOKIE)


async def test_delegate_token_401_for_the_secret_raises_auth_unavailable():
    """A drifted internal secret is web's fault, not the user's: it must not look like a
    logged-out session."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "invalid or missing internal secret"})

    with pytest.raises(AuthUnavailable):
        await _client(handler).delegate_token(cookie_header=COOKIE)


@pytest.mark.parametrize("status", [500, 503, 404])
async def test_delegate_token_unexpected_status_raises_auth_unavailable(status):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status)

    with pytest.raises(AuthUnavailable):
        await _client(handler).delegate_token(cookie_header=COOKIE)


async def test_delegate_token_transport_error_raises_auth_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(AuthUnavailable):
        await _client(handler).delegate_token(cookie_header=COOKIE)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"token_type": "Bearer"}),
        httpx.Response(200, json={"access_token": ""}),
        httpx.Response(200, json={"access_token": 42}),
        httpx.Response(200, json=["jwt"]),
    ],
)
async def test_delegate_token_malformed_body_raises_auth_unavailable(response):
    with pytest.raises(AuthUnavailable):
        await _client(lambda request: response).delegate_token(cookie_header=COOKIE)


async def test_delegate_token_asks_for_a_scope_only_when_given_one():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        return _token_response()

    client = _client(handler)
    await client.delegate_token(cookie_header=COOKIE)
    await client.delegate_token(cookie_header=COOKIE, scope="consent:write")

    assert bodies[0] == b""
    assert json.loads(bodies[1]) == {"scope": "consent:write"}
