"""Who may call agent's API: web's internal secret *and* a delegated token for the user.

A probe route stands in for PD-22's routes, which take the same `authenticate` dependency.
"""

import time

import pytest
from agent.api.app import create_app
from agent.api.deps import Caller, authenticate
from agent.settings import load_settings
from fastapi import Depends
from fastapi.testclient import TestClient
from shared.delegated_token import DelegatedTokenVerifier, JwksCache, JwksUnavailable

_SECRET = "s3cret"  # pragma: allowlist secret


class _NoopPool:
    async def open(self, wait=False):
        pass

    async def close(self):
        pass


@pytest.fixture
def client(monkeypatch, fetch):
    monkeypatch.setenv(
        "AGENT_DATABASE_URL", "postgresql://agent:pw@localhost/app"  # pragma: allowlist secret
    )
    monkeypatch.setenv("AGENT_INTERNAL_SECRET", _SECRET)
    monkeypatch.setenv("AGENT_AUTH_JWKS_URL", "http://auth-api:8001/.well-known/jwks.json")
    monkeypatch.setenv("AGENT_PORTFOLIO_API_URL", "http://portfolio-api:8002")
    verifier = DelegatedTokenVerifier(JwksCache(fetch), audience="agent")
    app = create_app(load_settings(), token_verifier=verifier, pool=_NoopPool())

    @app.get("/probe")
    async def probe(caller: Caller = Depends(authenticate)) -> dict:
        return {"user_id": str(caller.user_id)}

    with TestClient(app) as test_client:
        yield test_client


def _headers(*, secret=_SECRET, token=None, authorization=None) -> dict:
    headers = {}
    if secret is not None:
        headers["X-Internal-Secret"] = secret
    if authorization is not None:
        headers["Authorization"] = authorization
    elif token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def test_a_valid_secret_and_token_reach_the_route_as_the_tokens_user(client, signer, user_id):
    response = client.get("/probe", headers=_headers(token=signer.mint()))

    assert response.status_code == 200
    assert response.json() == {"user_id": str(user_id)}


def test_no_credentials_at_all_is_401(client):
    assert client.get("/probe").status_code == 401


def test_a_token_without_the_secret_is_401(client, signer):
    response = client.get("/probe", headers=_headers(secret=None, token=signer.mint()))

    assert response.status_code == 401
    assert "internal secret" in response.json()["detail"]


def test_a_wrong_secret_is_401(client, signer):
    response = client.get("/probe", headers=_headers(secret="nope", token=signer.mint()))

    assert response.status_code == 401


def test_a_secret_with_a_non_ascii_byte_is_401_not_500(client, signer):
    # Starlette decodes header bytes as latin-1; compare_digest on str would raise TypeError.
    response = client.get(
        "/probe",
        headers=[(b"X-Internal-Secret", b"s3cr\xe9t"), (b"Authorization", b"Bearer x")],
    )

    assert response.status_code == 401


def test_the_secret_without_a_token_is_401_with_a_bearer_challenge(client):
    response = client.get("/probe", headers=_headers())

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize("authorization", ["Basic abc", "Bearer", "Bearer a b", "token"])
def test_a_malformed_authorization_header_is_401(client, authorization):
    response = client.get("/probe", headers=_headers(authorization=authorization))

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_an_expired_token_is_401(client, signer):
    now = int(time.time())
    token = signer.mint(iat=now - 600, exp=now - 300)

    response = client.get("/probe", headers=_headers(token=token))

    assert response.status_code == 401
    assert "expired" in response.json()["detail"]


def test_a_token_minted_only_for_portfolio_is_401(client, signer):
    response = client.get("/probe", headers=_headers(token=signer.mint(aud=["portfolio"])))

    assert response.status_code == 401
    assert "audience" in response.json()["detail"]


def test_a_token_signed_by_another_key_with_the_same_kid_is_401(client, signer, other_signer):
    forger = other_signer
    forger.kid = signer.kid

    response = client.get("/probe", headers=_headers(token=forger.mint()))

    assert response.status_code == 401


def test_a_token_without_the_read_scope_is_401(client, signer):
    response = client.get("/probe", headers=_headers(token=signer.mint(scope="other")))

    assert response.status_code == 401


def test_a_rejection_never_echoes_the_token(client, signer):
    token = signer.mint(aud=["portfolio"])

    response = client.get("/probe", headers=_headers(token=token))

    assert token not in response.text


def test_unavailable_keys_are_503_not_401(client, signer, fetch):
    # auth being down says nothing about the token; a 401 would tell web a good token is bad.
    fetch.error = JwksUnavailable("auth unreachable")

    response = client.get("/probe", headers=_headers(token=signer.mint()))

    assert response.status_code == 503


def test_a_bad_secret_is_refused_before_the_keys_are_fetched(client, signer, fetch):
    client.get("/probe", headers=_headers(secret="nope", token=signer.mint()))

    assert fetch.calls == 0


def test_the_callers_repr_never_shows_the_token(client, signer, user_id):
    token = signer.mint()
    seen = {}

    @client.app.get("/repr")
    async def show(caller: Caller = Depends(authenticate)) -> dict:
        seen["caller"] = caller
        return {}

    client.get("/repr", headers=_headers(token=token))

    assert seen["caller"].token == token
    assert token not in repr(seen["caller"])
    assert str(user_id) in repr(seen["caller"])
