"""How create_app picks web's agent client (PD-25): the real one when both agent settings are
set, otherwise one that always reports Pedro unavailable, so the pages never depend on agent."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from web.agent_client.http_client import HttpAgentClient
from web.agent_client.unconfigured import UnconfiguredAgentClient
from web.api.app import create_app
from web.settings import Settings

_BRAND_DIR = Path(__file__).resolve().parents[4] / "brand"


def _settings(**agent) -> Settings:
    return Settings(
        auth_api_url="http://auth.invalid",
        internal_secret="s",  # pragma: allowlist secret
        portfolio_api_url="http://portfolio.invalid",
        portfolio_internal_secret="p",  # pragma: allowlist secret
        brand_dir=_BRAND_DIR,
        cookie_secure=False,
        api_host="127.0.0.1",
        api_port=8000,
        http_timeout_seconds=5.0,
        **agent,
    )


def _agent_client(settings: Settings):
    with TestClient(create_app(settings)) as client:
        return client.app.state.agent_client


def test_both_agent_settings_give_the_http_client():
    settings = _settings(agent_api_url="http://agent.invalid", agent_internal_secret="a")

    assert isinstance(_agent_client(settings), HttpAgentClient)


@pytest.mark.parametrize(
    "agent",
    [
        {},
        {"agent_api_url": "http://agent.invalid"},
        {"agent_internal_secret": "a"},  # pragma: allowlist secret
    ],
)
def test_a_missing_agent_setting_gives_the_unconfigured_client(agent):
    assert isinstance(_agent_client(_settings(**agent)), UnconfiguredAgentClient)


def test_health_never_calls_agent():
    """agent's contract: web's /health must not probe agent, or agent being down would take
    web out of its load balancer with it."""
    with TestClient(create_app(_settings())) as client:
        response = client.get("/health")

    assert response.status_code == 200
