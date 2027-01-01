import pytest
from web import settings as settings_module
from web.settings import SettingsError, load_settings


@pytest.fixture(autouse=True)
def no_dotenv(monkeypatch):
    # Prevent load_settings() from reading a real .env file during tests.
    monkeypatch.setattr(settings_module, "load_dotenv", lambda *args, **kwargs: None)


@pytest.fixture(autouse=True)
def base_env(monkeypatch):
    monkeypatch.setenv("WEB_AUTH_API_URL", "http://localhost:8001")
    monkeypatch.setenv("WEB_INTERNAL_SECRET", "test-secret")
    monkeypatch.setenv("WEB_PORTFOLIO_API_URL", "http://localhost:8002")
    monkeypatch.setenv("WEB_PORTFOLIO_INTERNAL_SECRET", "test-portfolio-secret")


def test_loads_auth_api_url_from_env():
    result = load_settings()

    assert result.auth_api_url == "http://localhost:8001"


def test_trailing_slash_is_stripped_from_auth_api_url(monkeypatch):
    monkeypatch.setenv("WEB_AUTH_API_URL", "http://localhost:8001/")

    assert load_settings().auth_api_url == "http://localhost:8001"


def test_missing_auth_api_url_raises(monkeypatch):
    monkeypatch.delenv("WEB_AUTH_API_URL", raising=False)

    with pytest.raises(SettingsError, match="WEB_AUTH_API_URL"):
        load_settings()


def test_missing_internal_secret_raises(monkeypatch):
    monkeypatch.delenv("WEB_INTERNAL_SECRET", raising=False)

    with pytest.raises(SettingsError, match="WEB_INTERNAL_SECRET"):
        load_settings()


def test_loads_portfolio_api_url_from_env():
    result = load_settings()

    assert result.portfolio_api_url == "http://localhost:8002"


def test_trailing_slash_is_stripped_from_portfolio_api_url(monkeypatch):
    monkeypatch.setenv("WEB_PORTFOLIO_API_URL", "http://localhost:8002/")

    assert load_settings().portfolio_api_url == "http://localhost:8002"


def test_missing_portfolio_api_url_raises(monkeypatch):
    monkeypatch.delenv("WEB_PORTFOLIO_API_URL", raising=False)

    with pytest.raises(SettingsError, match="WEB_PORTFOLIO_API_URL"):
        load_settings()


def test_missing_portfolio_internal_secret_raises(monkeypatch):
    monkeypatch.delenv("WEB_PORTFOLIO_INTERNAL_SECRET", raising=False)

    with pytest.raises(SettingsError, match="WEB_PORTFOLIO_INTERNAL_SECRET"):
        load_settings()


def test_defaults_are_applied():
    result = load_settings()

    assert result.cookie_secure is True
    assert result.api_host == "0.0.0.0"
    assert result.api_port == 8000
    assert result.http_timeout_seconds == 10.0
    assert result.brand_dir.name == "brand"


def test_overrides_are_read_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_COOKIE_SECURE", "false")
    monkeypatch.setenv("WEB_API_HOST", "127.0.0.1")
    monkeypatch.setenv("WEB_API_PORT", "9000")
    monkeypatch.setenv("WEB_HTTP_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("WEB_BRAND_DIR", str(tmp_path))

    result = load_settings()

    assert result.cookie_secure is False
    assert result.api_host == "127.0.0.1"
    assert result.api_port == 9000
    assert result.http_timeout_seconds == 5.0
    assert result.brand_dir == tmp_path


def test_empty_cookie_secure_falls_back_to_the_default(monkeypatch):
    # An env var present but empty (WEB_COOKIE_SECURE= in a .env, or an unset compose variable
    # interpolating to nothing) must not be read as "false" -- that would silently drop the
    # Secure flag from the CSRF and session cookies in production.
    monkeypatch.setenv("WEB_COOKIE_SECURE", "")

    assert load_settings().cookie_secure is True


def test_whitespace_only_cookie_secure_falls_back_to_the_default(monkeypatch):
    monkeypatch.setenv("WEB_COOKIE_SECURE", "   ")

    assert load_settings().cookie_secure is True


def test_explicit_false_still_disables_cookie_secure(monkeypatch):
    monkeypatch.setenv("WEB_COOKIE_SECURE", "false")

    assert load_settings().cookie_secure is False


# --- agent (PD-25): optional, so web runs with or without Pedro ------------------------------


@pytest.fixture
def no_agent_env(monkeypatch):
    for name in (
        "WEB_AGENT_API_URL",
        "WEB_AGENT_INTERNAL_SECRET",
        "WEB_AGENT_STREAM_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)


def test_agent_settings_are_optional(no_agent_env):
    result = load_settings()

    assert result.agent_api_url is None
    assert result.agent_internal_secret is None
    assert result.agent_stream_timeout_seconds == 150.0


def test_agent_settings_are_read_from_env(no_agent_env, monkeypatch):
    monkeypatch.setenv("WEB_AGENT_API_URL", "http://localhost:8004/")
    monkeypatch.setenv("WEB_AGENT_INTERNAL_SECRET", "agent-secret")
    monkeypatch.setenv("WEB_AGENT_STREAM_TIMEOUT_SECONDS", "200")

    result = load_settings()

    assert result.agent_api_url == "http://localhost:8004"
    assert result.agent_internal_secret == "agent-secret"  # pragma: allowlist secret
    assert result.agent_stream_timeout_seconds == 200.0


def test_empty_agent_settings_count_as_unset(no_agent_env, monkeypatch):
    monkeypatch.setenv("WEB_AGENT_API_URL", "")
    monkeypatch.setenv("WEB_AGENT_INTERNAL_SECRET", "  ")

    result = load_settings()

    assert result.agent_api_url is None
    assert result.agent_internal_secret is None


def test_a_stream_timeout_shorter_than_agents_turn_is_refused(no_agent_env, monkeypatch):
    """agent ends a turn at 120s with its own event; a shorter read timeout in web would cut
    every long answer off before agent could say why."""
    monkeypatch.setenv("WEB_AGENT_STREAM_TIMEOUT_SECONDS", "60")

    with pytest.raises(SettingsError, match="WEB_AGENT_STREAM_TIMEOUT_SECONDS"):
        load_settings()


# --- data-store (MC-3): optional, so web runs with or without the macro page -------------------


@pytest.fixture
def no_data_store_env(monkeypatch):
    monkeypatch.delenv("WEB_DATA_STORE_API_URL", raising=False)
    monkeypatch.delenv("WEB_DATA_STORE_INTERNAL_SECRET", raising=False)


def test_data_store_settings_are_optional(no_data_store_env):
    result = load_settings()

    assert result.data_store_api_url is None
    assert result.data_store_internal_secret is None


def test_data_store_settings_are_read_from_env(no_data_store_env, monkeypatch):
    monkeypatch.setenv("WEB_DATA_STORE_API_URL", "http://localhost:8000/")
    monkeypatch.setenv("WEB_DATA_STORE_INTERNAL_SECRET", "data-store-secret")

    result = load_settings()

    assert result.data_store_api_url == "http://localhost:8000"
    assert result.data_store_internal_secret == "data-store-secret"  # pragma: allowlist secret


def test_empty_data_store_settings_count_as_unset(no_data_store_env, monkeypatch):
    monkeypatch.setenv("WEB_DATA_STORE_API_URL", "  ")
    monkeypatch.setenv("WEB_DATA_STORE_INTERNAL_SECRET", "")

    result = load_settings()

    assert result.data_store_api_url is None
    assert result.data_store_internal_secret is None
