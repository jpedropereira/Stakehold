"""Fakes shared by agent's unit and integration tests.

- A signer standing in for `auth`, and a fake JWKS fetch, for the API. The signer repeats the
  small one in `shared`'s delegated-token tests, since a conftest from another service can't be
  imported.
- portfolio's response shapes, for the fake and HTTP portfolio clients.

Test files can't import from each other (root CLAUDE.md), so everything shared is a fixture.
"""

import base64
import hashlib
import json
import time
import uuid
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

TOKEN_USER_ID = uuid.UUID("01900000-0000-7000-8000-000000000001")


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

    def mint(self, **overrides) -> str:
        now = int(time.time())
        claims = {
            "iss": "auth",
            "sub": str(TOKEN_USER_ID),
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
        return jwt.encode(
            claims, self.private_key, algorithm="EdDSA", headers={"kid": self.kid, "typ": "JWT"}
        )


class FakeFetch:
    """Returns the signer's JWKS; counts calls; can be told to fail."""

    def __init__(self, jwks: dict) -> None:
        self.jwks = jwks
        self.calls = 0
        self.error: Exception | None = None

    def __call__(self) -> dict:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.jwks


@pytest.fixture
def user_id() -> uuid.UUID:
    return TOKEN_USER_ID


@pytest.fixture
def signer() -> Signer:
    return Signer()


@pytest.fixture
def other_signer() -> Signer:
    return Signer()


@pytest.fixture
def fetch(signer) -> FakeFetch:
    return FakeFetch(signer.jwks())


# --- portfolio's response shapes (PD-14) ---
# Raw JSON as portfolio serves it (services/portfolio/src/portfolio/api/models.py): Decimals as
# strings, risk figures as floats. Each builder takes overrides so a test states only what it
# checks.


def _figure(value: float | None = 0.12, **overrides) -> dict[str, Any]:
    figure = {
        "value": value,
        "window_start": "2023-11-30",
        "window_end": "2026-11-27",
        "frequency": "daily",
        "q": 252.0,
        "n_obs": 750,
        "n_gaps": 0,
        "flags": [],
        "reason": None if value is not None else "insufficient history",
        "standard_error": None,
    }
    figure.update(overrides)
    return figure


class Payloads:
    @staticmethod
    def figure(value: float | None = 0.12, **overrides) -> dict[str, Any]:
        return _figure(value, **overrides)

    @staticmethod
    def account(**overrides) -> dict[str, Any]:
        account = {
            "account_label": "Main broker",
            "quantity": "10",
            "native_currency": "EUR",
            "average_cost_native": "100.00",
            "cost_basis_eur": "1000.00",
            "market_value_native": "1200.00",
            "market_value_eur": "1200.00",
            "unrealized_return_eur": "200.00",
        }
        account.update(overrides)
        return account

    @staticmethod
    def holding(ticker: str = "VWCE.DE", market_value_eur: str | None = "1200.00", **overrides):
        priced = market_value_eur is not None
        holding = {
            "canonical_ticker": ticker,
            "quantity": "10",
            "average_cost_eur": "100.00",
            "cost_basis_eur": "1000.00",
            "native_currency": "EUR",
            "mixed_currency": False,
            "average_cost_native": "100.00",
            "market_value_native": market_value_eur,
            "priced": priced,
            "price_date": "2026-11-27" if priced else None,
            "market_value_eur": market_value_eur,
            "unrealized_return_eur": "200.00" if priced else None,
            "unrealized_return_pct": "0.2000" if priced else None,
            "dividends_received_eur": "12.34" if priced else None,
            "total_return_eur": "212.34" if priced else None,
            "total_return_pct": "0.2123" if priced else None,
            "accounts": [Payloads.account(market_value_eur=market_value_eur)],
        }
        holding.update(overrides)
        return holding

    @staticmethod
    def holdings(holdings: list[dict] | None = None, totals: Any = "default") -> dict[str, Any]:
        if totals == "default":
            totals = {
                "price_date": "2026-11-27",
                "market_value_eur": "1200.00",
                "cost_basis_eur": "1000.00",
                "dividends_received_eur": "12.34",
                "total_return_eur": "212.34",
                "total_return_pct": "0.2123",
            }
        return {
            "holdings": [Payloads.holding()] if holdings is None else holdings,
            "totals": totals,
        }

    @staticmethod
    def value_point(day: str, market_value_eur: str = "1000.00") -> dict[str, Any]:
        return {
            "price_date": day,
            "market_value_eur": market_value_eur,
            "cost_basis_eur": "900.00",
            "dividends_received_eur": "0.00",
            "total_return_eur": "100.00",
            "total_return_pct": "0.1111",
        }

    @staticmethod
    def returns(days: list[str] | None = None) -> dict[str, Any]:
        days = ["2026-01-02", "2026-01-30", "2026-02-27"] if days is None else days
        return {"series": [Payloads.value_point(d) for d in days]}

    @staticmethod
    def excluded(ticker: str = "XYZ.L", status: str = "not_tracked") -> dict[str, Any]:
        return {"ticker": ticker, "status": status, "reason": "not tracked"}

    @staticmethod
    def twr(days: list[str] | None = None, excluded: list[dict] | None = None) -> dict[str, Any]:
        days = ["2026-01-02", "2026-01-30", "2026-02-27"] if days is None else days
        excluded = [] if excluded is None else excluded
        return {
            "base_date": days[0] if days else None,
            "points": [
                {"price_date": d, "twr_return": "0.0010", "twr_growth": "1.0500"} for d in days
            ],
            "n_gaps": 0,
            "n_excluded": len(excluded),
            "excluded": excluded,
        }

    @staticmethod
    def window(label: str = "3Y", **overrides) -> dict[str, Any]:
        names = (
            "cumulative_return",
            "cagr",
            "volatility",
            "downside_deviation",
            "sharpe",
            "sortino",
            "max_drawdown",
            "calmar",
            "var_95",
            "cvar_95",
            "var_99",
            "cvar_99",
        )
        window = {name: _figure() for name in names}
        window.update(
            {
                "label": label,
                "start": "2023-11-30",
                "end": "2026-11-27",
                "covered": True,
                "peak_date": "2025-02-14",
                "trough_date": "2025-04-08",
                "recovery_date": None,
                "max_days_under_water": 120,
                "relative": {
                    name: _figure(0.9, frequency="weekly", q=52.0, n_obs=156)
                    for name in ("beta", "correlation", "tracking_error", "information_ratio")
                },
            }
        )
        window.update(overrides)
        return window

    @staticmethod
    def ex_post(windows: list[dict] | None = None, excluded: list[dict] | None = None):
        windows = (
            [Payloads.window(label) for label in ("1Y", "3Y", "5Y", "10Y", "Max")]
            if windows is None
            else windows
        )
        excluded = [] if excluded is None else excluded
        return {
            "label": "ex-post · invested assets",
            "base_date": "2019-03-01",
            "end_date": "2026-11-27",
            "rf_available": True,
            "benchmark": {
                "ticker": "VWCE.DE",
                "available": True,
                "reason": None,
                "first_date": "2019-07-25",
            },
            "windows": windows,
            "n_excluded": len(excluded),
            "excluded": excluded,
            "rolling": {"window": "1Y", "step": "monthly", "volatility": [], "sharpe": []},
            "regimes": {
                "available": False,
                "reason": "no regimes loaded",
                "total_loaded": 0,
                "rows": [],
            },
        }


@pytest.fixture
def payloads() -> type[Payloads]:
    return Payloads
