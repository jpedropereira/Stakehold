import base64
import hashlib
import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi import FastAPI
from fastapi.testclient import TestClient
from portfolio.api.routes import delegated_read_router, health_router, router
from portfolio.api.security import (
    INTERNAL_CALLER,
    authenticate_reader,
    require_internal_secret,
)
from portfolio.settings import Settings


@pytest.fixture
def client():
    """A bare FastAPI app wired with the real routes but with auth bypassed -- auth itself is
    covered by test_security.py, so route tests stub only `portfolio.jobs`, per-test. Mirrors
    data-store's own tests/unit/api/conftest.py.

    `app.state.settings` is still set, even with auth bypassed -- every route now depends on
    `get_settings` to pass its own `Settings` into `jobs.*` (see jobs.py's module docstring), and
    a route test stubs `jobs.*` outright so the placeholder value here is never read for real."""
    app = FastAPI()
    app.include_router(health_router)
    app.include_router(router)
    app.include_router(delegated_read_router)
    app.dependency_overrides[require_internal_secret] = lambda: None
    # The read routes authenticate either caller. Standing in as web keeps the route tests'
    # explicit user_id meaningful; test_delegated_tokens.py covers both callers for real.
    app.dependency_overrides[authenticate_reader] = lambda: INTERNAL_CALLER
    app.state.settings = Settings(
        database_url="postgresql://unused/unused",  # pragma: allowlist secret
        admin_database_url="postgresql://unused/unused",  # pragma: allowlist secret
        datastore_api_url=None,
        internal_api_secret=None,
        api_internal_secret="unused",  # pragma: allowlist secret
        api_host="0.0.0.0",  # noqa
        api_port=8002,
    )
    return TestClient(app)


# --- delegated tokens: a stand-in for auth's signer and JWKS endpoint ---
# Repeated from services/shared/tests/unit/delegated_token/conftest.py, which can't be imported
# from here (test modules aren't packages; see CLAUDE.md).


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class Signer:
    def __init__(self) -> None:
        self.private_key = ed25519.Ed25519PrivateKey.generate()
        raw = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
        )
        self.x = _b64url(raw)
        self.kid = _b64url(hashlib.sha256(raw).digest())

    def jwks(self) -> dict:
        return {
            "keys": [
                {
                    "kty": "OKP",
                    "crv": "Ed25519",
                    "x": self.x,
                    "kid": self.kid,
                    "alg": "EdDSA",
                    "use": "sig",
                }
            ]
        }

    def mint(self, user_id: uuid.UUID, **claim_overrides) -> str:
        now = int(time.time())
        claims = {
            "iss": "auth",
            "sub": str(user_id),
            "aud": ["agent", "portfolio"],
            "azp": "agent",
            "scope": "portfolio:read",
            "iat": now,
            "exp": now + 300,
            "jti": uuid.uuid4().hex,
        }
        claims.update(claim_overrides)
        return jwt.encode(claims, self.private_key, algorithm="EdDSA", headers={"kid": self.kid})


class FakeFetch:
    """Serves the signer's JWKS, or raises `error` when one is set."""

    def __init__(self, jwks: dict) -> None:
        self.jwks = jwks
        self.error: Exception | None = None

    def __call__(self) -> dict:
        if self.error is not None:
            raise self.error
        return self.jwks


@pytest.fixture
def signer() -> Signer:
    return Signer()


@pytest.fixture
def jwks_fetch(signer) -> FakeFetch:
    return FakeFetch(signer.jwks())
