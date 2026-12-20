"""The two ways into portfolio's API (PD-10): web's internal secret, on every route, and agent's
delegated token, on the read routes Pedro's tools use only.

Built through create_app() with a real DelegatedTokenVerifier over a fake JWKS fetch, so the
whole path runs: headers, verification, user_id resolution and the router split. Every job is
replaced by a recorder that raises `_JobReached`, so a test can tell "the request got to the
job" (and with which user_id) without building a valid response body for each route.
"""

import inspect
import logging
import uuid

import jwt
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from portfolio import jobs, risk_jobs, saved_lab_jobs
from portfolio.api.app import create_app
from portfolio.api.routes import delegated_read_router, router
from portfolio.errors import PortfolioError
from portfolio.settings import Settings
from shared.delegated_token import DelegatedTokenVerifier, JwksCache, JwksUnavailable

SECRET = "s3cret"  # pragma: allowlist secret
USER = uuid.UUID("01900000-0000-7000-8000-000000000001")
OTHER_USER = uuid.UUID("01900000-0000-7000-8000-000000000002")

# (path, job name) for the routes that act for one user.
USER_ROUTES = [
    ("/holdings", "get_holdings"),
    ("/holdings/mix", "get_holdings_mix"),
    ("/returns/portfolio", "get_portfolio_returns"),
    ("/contributions", "get_contributions"),
    ("/returns/portfolio/twr", "get_portfolio_twr"),
    ("/risk/ex-post", "get_ex_post_risk"),
]

_MIX = {"assets": [{"ticker": "IWDA.AS", "weight": "60"}, {"ticker": "AAPL", "weight": "40"}]}

# (path, body) for the routes that take a mix and no user_id.
MIX_ROUTES = [
    ("/risk/ex-ante", _MIX),
    ("/risk/look-through", _MIX),
    ("/labs/backtest", {**_MIX, "period": "1Y"}),
]


class _JobReached(PortfolioError):
    status_code = 299


@pytest.fixture
def calls(monkeypatch):
    """Replaces every function in the job modules with one that records its kwargs and raises
    `_JobReached` (answered as 299 by app.py's PortfolioError handler)."""
    recorded = []

    for module in (jobs, risk_jobs, saved_lab_jobs):
        for name, fn in inspect.getmembers(module, inspect.isfunction):
            if fn.__module__ != module.__name__:
                continue

            def record(*args, _name=name, **kwargs):
                recorded.append((_name, kwargs))
                raise _JobReached(_name)

            monkeypatch.setattr(module, name, record)
    return recorded


def _settings(**overrides):
    values = dict(
        database_url="postgresql://portfolio:pw@localhost/app",  # pragma: allowlist secret
        admin_database_url="postgresql://admin:pw@localhost/app",  # pragma: allowlist secret
        datastore_api_url=None,
        internal_api_secret=None,
        api_internal_secret=SECRET,
        api_host="0.0.0.0",  # noqa
        api_port=8002,
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def client(jwks_fetch, calls):
    verifier = DelegatedTokenVerifier(JwksCache(jwks_fetch), audience="portfolio")
    return TestClient(create_app(_settings(), token_verifier=verifier))


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _internal():
    return {"X-Internal-Secret": SECRET}


# --- the internal-secret path: unchanged for web ---


@pytest.mark.parametrize("path,job", USER_ROUTES)
def test_the_internal_secret_reads_the_user_id_it_names(client, calls, path, job):
    response = client.get(path, params={"user_id": str(USER)}, headers=_internal())

    assert response.status_code == 299
    assert [(name, kwargs["user_id"]) for name, kwargs in calls] == [(job, USER)]


@pytest.mark.parametrize("path,job", USER_ROUTES)
def test_the_internal_secret_must_still_name_a_user_id(client, calls, path, job):
    response = client.get(path, headers=_internal())

    assert response.status_code == 422
    assert calls == []


@pytest.mark.parametrize("path,body", MIX_ROUTES)
def test_the_internal_secret_reaches_the_mix_routes(client, calls, path, body):
    response = client.post(path, json=body, headers=_internal())

    assert response.status_code == 299
    assert len(calls) == 1


# --- the delegated path: agent ---


@pytest.mark.parametrize("path,job", USER_ROUTES)
def test_a_token_reads_its_own_subject_when_no_user_id_is_sent(client, calls, signer, path, job):
    response = client.get(path, headers=_bearer(signer.mint(USER)))

    assert response.status_code == 299
    assert [(name, kwargs["user_id"]) for name, kwargs in calls] == [(job, USER)]


@pytest.mark.parametrize("path,job", USER_ROUTES)
def test_a_token_may_name_its_own_subject(client, calls, signer, path, job):
    response = client.get(path, params={"user_id": str(USER)}, headers=_bearer(signer.mint(USER)))

    assert response.status_code == 299
    assert calls[0][1]["user_id"] == USER


@pytest.mark.parametrize("path,job", USER_ROUTES)
def test_a_token_naming_another_user_is_refused(client, calls, signer, caplog, path, job):
    token = signer.mint(USER)

    with caplog.at_level(logging.WARNING):
        response = client.get(path, params={"user_id": str(OTHER_USER)}, headers=_bearer(token))

    assert response.status_code == 403
    assert calls == []
    # Logged, since it means a bug or an injection attempt in the caller; never with the token.
    assert str(OTHER_USER) in caplog.text
    assert token not in caplog.text


@pytest.mark.parametrize("path,body", MIX_ROUTES)
def test_a_token_reaches_the_mix_routes(client, calls, signer, path, body):
    response = client.post(path, json=body, headers=_bearer(signer.mint(USER)))

    assert response.status_code == 299
    assert len(calls) == 1


# --- tokens that aren't accepted ---


def _hs256_token():
    return jwt.encode(
        {"iss": "auth", "sub": str(USER), "aud": "portfolio", "scope": "portfolio:read"},
        "k" * 32,
        algorithm="HS256",
    )


@pytest.mark.parametrize(
    "make_token",
    [
        pytest.param(lambda s: s.mint(USER, exp=1, iat=0), id="expired"),
        pytest.param(lambda s: s.mint(USER, aud=["agent"]), id="audience is agent only"),
        pytest.param(lambda s: s.mint(USER, scope="portfolio:write"), id="no read scope"),
        pytest.param(lambda s: type(s)().mint(USER), id="signed by an unknown key"),
        pytest.param(lambda s: _hs256_token(), id="hs256"),
        pytest.param(lambda s: "not-a-jwt", id="malformed"),
    ],
)
def test_a_rejected_token_is_a_401(client, calls, signer, make_token):
    response = client.get("/holdings", headers=_bearer(make_token(signer)))

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert calls == []


@pytest.mark.parametrize(
    "authorization", ["Bearer", "Bearer ", "Basic dXNlcjpwdw==", "bearer-ish token"]
)
def test_a_malformed_authorization_header_is_a_401(client, calls, authorization):
    response = client.get("/holdings", headers={"Authorization": authorization})

    assert response.status_code == 401
    assert calls == []


def test_unreachable_auth_keys_are_a_503_not_a_401(client, calls, signer, jwks_fetch):
    """Auth being down says nothing about the token: a 401 would tell agent a good token is bad."""
    jwks_fetch.error = JwksUnavailable("auth unreachable")

    response = client.get("/holdings", headers=_bearer(signer.mint(USER)))

    assert response.status_code == 503
    assert calls == []


def test_a_token_is_a_503_when_no_jwks_url_is_configured(calls, signer):
    client = TestClient(create_app(_settings(auth_jwks_url=None)))

    token_response = client.get("/holdings", headers=_bearer(signer.mint(USER)))
    secret_response = client.get("/holdings", params={"user_id": str(USER)}, headers=_internal())

    assert token_response.status_code == 503
    assert secret_response.status_code == 299


def test_no_credential_is_a_401(client, calls):
    response = client.get("/holdings", params={"user_id": str(USER)})

    assert response.status_code == 401
    assert calls == []


def test_a_wrong_secret_on_a_read_route_is_a_401(client, calls):
    response = client.get(
        "/holdings",
        params={"user_id": str(USER)},
        headers={"X-Internal-Secret": "wrong"},  # pragma: allowlist secret
    )

    assert response.status_code == 401
    assert calls == []


def test_both_credentials_at_once_are_a_401(client, calls, signer):
    response = client.get(
        "/holdings",
        params={"user_id": str(USER)},
        headers={**_internal(), **_bearer(signer.mint(USER))},
    )

    assert response.status_code == 401
    assert calls == []


# --- which routes accept a token ---


def test_the_routes_that_accept_a_token_are_exactly_pedros_reads():
    """Widening this set is a security decision, so it should show up as a change here."""
    accepted = {
        (method, route.path)
        for route in delegated_read_router.routes
        if isinstance(route, APIRoute)
        for method in route.methods
    }

    assert accepted == {
        ("GET", "/holdings"),
        ("GET", "/holdings/mix"),
        ("GET", "/returns/portfolio"),
        ("GET", "/contributions"),
        ("GET", "/returns/portfolio/twr"),
        ("GET", "/risk/ex-post"),
        ("POST", "/risk/ex-ante"),
        ("POST", "/risk/look-through"),
        ("POST", "/labs/backtest"),
    }


def _internal_only_routes():
    for route in router.routes:
        if not isinstance(route, APIRoute):
            continue
        # Path parameters filled with a placeholder; the request never gets past auth.
        path = route.path.replace("{ticker}", "AAPL").replace("{mapping_id}", "1")
        for method in sorted(route.methods):
            yield pytest.param(method, path, id=f"{method} {route.path}")


@pytest.mark.parametrize("method,path", list(_internal_only_routes()))
def test_every_other_route_refuses_a_token(client, calls, signer, method, path):
    """Enumerated from the router rather than listed, so a route added later is covered too."""
    response = client.request(
        method, path, params={"user_id": str(USER)}, headers=_bearer(signer.mint(USER))
    )

    assert response.status_code == 401
    assert calls == []


def test_a_write_route_refuses_a_token(client, calls, signer):
    response = client.post(
        "/transactions",
        json={"user_id": str(USER), "account_label": "A", "transactions": []},
        headers=_bearer(signer.mint(USER)),
    )

    assert response.status_code == 401
    assert calls == []
