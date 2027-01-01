from pathlib import Path

import pytest
from agent.models.catalogue import DEFAULT_CATALOGUE_PATH
from agent.settings import SettingsError, load_settings

_DB_URL = "postgresql://agent:pw@localhost:5435/app"  # pragma: allowlist secret
_ADMIN_URL = "postgresql://admin:pw@localhost:5435/app"  # pragma: allowlist secret
_CROSS_USER_URL = "postgresql://agent_cross_user:pw@localhost:5435/app"  # pragma: allowlist secret


def test_requires_the_database_url():
    with pytest.raises(SettingsError, match="AGENT_DATABASE_URL"):
        load_settings()


def test_an_empty_database_url_counts_as_unset(monkeypatch):
    monkeypatch.setenv("AGENT_DATABASE_URL", "")

    with pytest.raises(SettingsError, match="AGENT_DATABASE_URL"):
        load_settings()


def test_defaults_when_only_the_database_url_is_set(monkeypatch):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)

    settings = load_settings()

    assert settings.database_url == _DB_URL
    assert settings.admin_database_url is None
    assert settings.cross_user_database_url is None
    assert settings.internal_secret is None
    assert settings.auth_jwks_url is None
    assert settings.api_host == "0.0.0.0"
    assert settings.api_port == 8003
    assert settings.pool_min_size == 1
    assert settings.pool_max_size == 10
    assert settings.portfolio_api_url is None
    assert settings.http_timeout_seconds == 25.0
    assert settings.model_catalogue == DEFAULT_CATALOGUE_PATH


def test_reads_every_variable(monkeypatch):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv("APP_POSTGRES_ADMIN_DATABASE_URL", _ADMIN_URL)
    monkeypatch.setenv("AGENT_CROSS_USER_DATABASE_URL", _CROSS_USER_URL)
    monkeypatch.setenv("AGENT_INTERNAL_SECRET", "s3cret")
    monkeypatch.setenv("AGENT_AUTH_JWKS_URL", "http://auth-api:8001/.well-known/jwks.json")
    monkeypatch.setenv("AGENT_API_HOST", "127.0.0.1")
    monkeypatch.setenv("AGENT_API_PORT", "9003")
    monkeypatch.setenv("AGENT_POOL_MIN_SIZE", "2")
    monkeypatch.setenv("AGENT_POOL_MAX_SIZE", "4")
    monkeypatch.setenv("AGENT_PORTFOLIO_API_URL", "http://portfolio-api:8002/")
    monkeypatch.setenv("AGENT_HTTP_TIMEOUT_SECONDS", "12.5")
    monkeypatch.setenv("AGENT_MODEL_CATALOGUE", "/etc/agent/models.yaml")

    settings = load_settings()

    assert settings.admin_database_url == _ADMIN_URL
    assert settings.cross_user_database_url == _CROSS_USER_URL
    assert settings.internal_secret == "s3cret"  # pragma: allowlist secret
    assert settings.auth_jwks_url == "http://auth-api:8001/.well-known/jwks.json"
    assert settings.api_host == "127.0.0.1"
    assert settings.api_port == 9003
    assert settings.pool_min_size == 2
    assert settings.pool_max_size == 4
    # The trailing slash is dropped, so paths join without a doubled one.
    assert settings.portfolio_api_url == "http://portfolio-api:8002"
    assert settings.http_timeout_seconds == 12.5
    assert settings.model_catalogue == Path("/etc/agent/models.yaml")


def test_a_relative_catalogue_path_is_resolved_against_the_service_root(monkeypatch, tmp_path):
    # As the default is: not against wherever the process was started.
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv("AGENT_MODEL_CATALOGUE", "config/models.local.yaml")
    monkeypatch.chdir(tmp_path)

    settings = load_settings()

    assert settings.model_catalogue == DEFAULT_CATALOGUE_PATH.parent / "models.local.yaml"


@pytest.mark.parametrize(
    "name",
    [
        "APP_POSTGRES_ADMIN_DATABASE_URL",
        "AGENT_CROSS_USER_DATABASE_URL",
        "AGENT_INTERNAL_SECRET",
        "AGENT_AUTH_JWKS_URL",
        "AGENT_PORTFOLIO_API_URL",
    ],
)
def test_empty_optional_values_count_as_unset(monkeypatch, name):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv(name, "")

    settings = load_settings()

    assert settings.admin_database_url is None
    assert settings.cross_user_database_url is None
    assert settings.internal_secret is None
    assert settings.auth_jwks_url is None
    assert settings.portfolio_api_url is None


def test_a_non_numeric_timeout_is_a_settings_error_naming_it(monkeypatch):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv("AGENT_HTTP_TIMEOUT_SECONDS", "ten")

    with pytest.raises(SettingsError, match="AGENT_HTTP_TIMEOUT_SECONDS must be a number"):
        load_settings()


def test_settings_repr_hides_the_secret_and_database_passwords(monkeypatch):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv("APP_POSTGRES_ADMIN_DATABASE_URL", _ADMIN_URL)
    monkeypatch.setenv("AGENT_CROSS_USER_DATABASE_URL", _CROSS_USER_URL)
    monkeypatch.setenv("AGENT_INTERNAL_SECRET", "s3cret")

    text = repr(load_settings())

    assert "s3cret" not in text
    assert ":pw@" not in text


@pytest.mark.parametrize("name", ["AGENT_API_PORT", "AGENT_POOL_MIN_SIZE", "AGENT_POOL_MAX_SIZE"])
def test_a_non_numeric_integer_setting_is_a_settings_error_naming_it(monkeypatch, name):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv(name, "80o3")

    with pytest.raises(SettingsError, match=f"{name} must be an integer"):
        load_settings()


@pytest.mark.parametrize(
    "url",
    ["postgresql://:@app-postgres:5432/app", "postgresql://@app-postgres:5432/app"],
)
def test_a_cross_user_url_with_no_credentials_counts_as_unset(monkeypatch, url):
    # What the compose file builds when AGENT_CROSS_USER_POSTGRES_USER and _PASSWORD aren't set.
    # The URL is optional, so this must read as unset, not reach db init as a URL with no user.
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv("AGENT_CROSS_USER_DATABASE_URL", url)

    assert load_settings().cross_user_database_url is None


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://agent_cross_user:@app-postgres:5432/app",
        "postgresql://:pw@app-postgres:5432/app",  # pragma: allowlist secret
    ],
)
def test_a_cross_user_url_with_half_its_credentials_is_kept_for_db_init_to_refuse(monkeypatch, url):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv("AGENT_CROSS_USER_DATABASE_URL", url)

    assert load_settings().cross_user_database_url == url


@pytest.mark.parametrize("value", ["0", "-5", "nan", "inf"])
def test_the_timeout_must_be_a_positive_finite_number(monkeypatch, value):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv("AGENT_HTTP_TIMEOUT_SECONDS", value)

    with pytest.raises(SettingsError, match="AGENT_HTTP_TIMEOUT_SECONDS must be a positive"):
        load_settings()
