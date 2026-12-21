"""How create_app picks web's data-store client (MC-3): the real one when both data-store settings
are set, otherwise one that reports the macro data isn't set up, so no other page depends on
data-store."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from web.api.app import create_app
from web.datastore_client.http_client import HttpDataStoreClient
from web.datastore_client.unconfigured import UnconfiguredDataStoreClient
from web.settings import Settings

_BRAND_DIR = Path(__file__).resolve().parents[4] / "brand"


def _settings(**data_store) -> Settings:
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
        **data_store,
    )


def _datastore_client(settings: Settings):
    with TestClient(create_app(settings)) as client:
        return client.app.state.datastore_client


def test_both_data_store_settings_give_the_http_client():
    settings = _settings(
        data_store_api_url="http://data-store.invalid",
        data_store_internal_secret="d",  # pragma: allowlist secret
    )

    assert isinstance(_datastore_client(settings), HttpDataStoreClient)


@pytest.mark.parametrize(
    "data_store",
    [
        {},
        {"data_store_api_url": "http://data-store.invalid"},
        {"data_store_internal_secret": "d"},  # pragma: allowlist secret
    ],
)
def test_a_missing_data_store_setting_gives_the_unconfigured_client(data_store):
    assert isinstance(_datastore_client(_settings(**data_store)), UnconfiguredDataStoreClient)
