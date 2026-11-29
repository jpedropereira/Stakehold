"""Fixtures for the delegated-token verifier: a signer standing in for `auth`, a fake JWKS fetch,
and a fake clock for the cache.

The signer builds its JWKS the way `auth.signing.public_jwks` does (RFC 7638 thumbprint as `kid`),
but shared can't import auth -- auth depends on shared -- so auth's own suite carries the round-trip
test against the real minter.
"""

import base64
import hashlib
import json
import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

USER_ID = uuid.UUID("01900000-0000-7000-8000-000000000001")


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class Signer:
    def __init__(self) -> None:
        self.private_key = ed25519.Ed25519PrivateKey.generate()
        raw = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
        )
        self.x = _b64url(raw)
        canonical = json.dumps(
            {"crv": "Ed25519", "kty": "OKP", "x": self.x}, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        self.kid = _b64url(hashlib.sha256(canonical).digest())
        self.public_raw = raw

    def jwk(self) -> dict:
        return {
            "kty": "OKP",
            "crv": "Ed25519",
            "x": self.x,
            "kid": self.kid,
            "alg": "EdDSA",
            "use": "sig",
        }

    def jwks(self) -> dict:
        return {"keys": [self.jwk()]}

    def claims(self, **overrides) -> dict:
        now = int(time.time())
        claims = {
            "iss": "auth",
            "sub": str(USER_ID),
            "aud": ["agent", "portfolio"],
            "azp": "agent",
            "scope": "portfolio:read",
            "iat": now,
            "exp": now + 300,
            "jti": uuid.uuid4().hex,
        }
        for name, value in overrides.items():
            if value is None:
                claims.pop(name, None)
            else:
                claims[name] = value
        return claims

    def mint(self, *, headers: dict | None = None, **claim_overrides) -> str:
        header = {"kid": self.kid, "typ": "JWT"}
        header.update(headers or {})
        return jwt.encode(
            self.claims(**claim_overrides), self.private_key, algorithm="EdDSA", headers=header
        )


class FakeFetch:
    """Returns whatever JWKS is current; counts calls; can be told to fail."""

    def __init__(self, jwks: dict) -> None:
        self.jwks = jwks
        self.calls = 0
        self.error: Exception | None = None

    def __call__(self) -> dict:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.jwks


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def user_id() -> uuid.UUID:
    return USER_ID


@pytest.fixture
def signer() -> Signer:
    return Signer()


@pytest.fixture
def other_signer() -> Signer:
    return Signer()


@pytest.fixture
def fetch(signer) -> FakeFetch:
    return FakeFetch(signer.jwks())


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()
