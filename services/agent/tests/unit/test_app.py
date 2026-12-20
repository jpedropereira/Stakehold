"""create_app's startup checks, the pool's lifecycle, and /health, with a fake async pool."""

from contextlib import asynccontextmanager

import pytest
import yaml
from agent.api.app import create_app
from agent.models.catalogue import DEFAULT_CATALOGUE_PATH, parse_catalogue
from agent.settings import SettingsError, load_settings
from fastapi.testclient import TestClient

_DB_URL = "postgresql://agent:pw@localhost:5435/app"  # pragma: allowlist secret


class _FakeCursor:
    def __init__(self, pool):
        self._pool = pool

    async def execute(self, query, params=None):
        self._pool.queries.append(query)

    async def fetchone(self):
        return self._pool.row

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeConnection:
    def __init__(self, pool):
        self._pool = pool

    def cursor(self):
        return _FakeCursor(self._pool)


# current_schema(), then to_regclass() for each table, as the probe selects them.
HEALTHY = (
    "agent",
    "conversations",
    "messages",
    "runs",
    "model_calls",
    "consent_changes",
    "pedro_model_preferences",
    "pedro_preferences",
)


class FakePool:
    """Stands in for shared.db.aio's AsyncConnectionPool."""

    def __init__(
        self,
        *,
        row=HEALTHY,
        error: Exception | None = None,
        open_error: Exception | None = None,
    ):
        self.open_error = open_error
        self.row = row
        self.error = error
        self.queries = []
        self.opened = False
        self.closed = False

    async def open(self, wait=False):
        if self.open_error is not None:
            raise self.open_error
        self.opened = True

    async def close(self):
        self.closed = True

    @asynccontextmanager
    async def connection(self):
        if self.error is not None:
            raise self.error
        yield _FakeConnection(self)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv("AGENT_INTERNAL_SECRET", "s3cret")
    monkeypatch.setenv("AGENT_AUTH_JWKS_URL", "http://auth-api:8001/.well-known/jwks.json")
    monkeypatch.setenv("AGENT_PORTFOLIO_API_URL", "http://portfolio-api:8002")


def test_create_app_refuses_to_start_without_the_internal_secret(env, monkeypatch):
    monkeypatch.delenv("AGENT_INTERNAL_SECRET")

    with pytest.raises(SettingsError, match="AGENT_INTERNAL_SECRET"):
        create_app(load_settings(), pool=FakePool())


def test_create_app_refuses_to_start_without_the_jwks_url(env, monkeypatch):
    monkeypatch.delenv("AGENT_AUTH_JWKS_URL")

    with pytest.raises(SettingsError, match="AGENT_AUTH_JWKS_URL"):
        create_app(load_settings(), pool=FakePool())


def test_create_app_refuses_to_start_without_portfolio_s_url(env, monkeypatch):
    monkeypatch.delenv("AGENT_PORTFOLIO_API_URL")

    with pytest.raises(SettingsError, match="AGENT_PORTFOLIO_API_URL"):
        create_app(load_settings(), pool=FakePool())


def test_create_app_refuses_a_catalogue_missing_a_persona_s_model(env):
    data = yaml.safe_load(DEFAULT_CATALOGUE_PATH.read_text())
    data["models"] = [m for m in data["models"] if m["id"] != "anthropic:claude-sonnet-5-5"]
    data["default"] = data["models"][0]["id"]

    with pytest.raises(SettingsError, match="anthropic:claude-sonnet-5-5"):
        create_app(load_settings(), pool=FakePool(), catalogue=parse_catalogue(data))


def test_the_portfolio_http_client_is_built_from_settings_and_closed_on_shutdown(env, monkeypatch):
    from agent.api import app as app_module

    built = []

    class FakeHttpClient:
        closed = False

        async def aclose(self):
            self.closed = True

    def factory(base_url, *, timeout):
        built.append((base_url, timeout))
        return FakeHttpClient()

    monkeypatch.setattr(app_module, "portfolio_http_client", factory)
    monkeypatch.setenv("AGENT_HTTP_TIMEOUT_SECONDS", "9")
    app = create_app(load_settings(), pool=FakePool())

    with TestClient(app):
        assert app.state.portfolio_http.closed is False

    assert built == [("http://portfolio-api:8002", 9.0)]
    assert app.state.portfolio_http.closed is True


class _Closeable:
    closed = False

    async def aclose(self):
        self.closed = True


def test_the_portfolio_http_client_is_closed_when_the_pool_fails_to_open(env, monkeypatch):
    from agent.api import app as app_module

    http = _Closeable()
    monkeypatch.setattr(app_module, "portfolio_http_client", lambda url, *, timeout: http)
    app = create_app(load_settings(), pool=FakePool(open_error=OSError("db down")))

    with pytest.raises(OSError):
        with TestClient(app):
            pass

    assert http.closed is True


def test_the_models_built_for_runs_are_closed_on_shutdown(env, monkeypatch):
    from agent.api import app as app_module

    built = []

    def build(entry):
        model = _Closeable()
        built.append(model)
        return model

    monkeypatch.setattr(app_module, "build_chat_model", build)
    app = create_app(load_settings(), pool=FakePool())

    with TestClient(app):
        entry = app.state.chat.catalogue.default
        # One model per catalogue entry, however many runs use it.
        assert app.state.chat.model_factory(entry) is app.state.chat.model_factory(entry)
        assert built[0].closed is False

    assert [m.closed for m in built] == [True]


class _FailsToClose:
    async def aclose(self):
        raise OSError("connection reset")


def test_a_model_that_fails_to_close_does_not_leave_the_others_open(env, monkeypatch, caplog):
    from agent.api import app as app_module

    built = []

    def build(entry):
        model = _FailsToClose() if not built else _Closeable()
        built.append(model)
        return model

    monkeypatch.setattr(app_module, "build_chat_model", build)
    app = create_app(load_settings(), pool=FakePool())
    first, second = list(app.state.chat.catalogue.entries.values())[:2]

    with TestClient(app):
        app.state.chat.model_factory(first)
        app.state.chat.model_factory(second)

    assert built[1].closed is True
    assert f"closing model {first.id} failed: OSError" in caplog.text


def test_the_portfolio_url_is_logged_only_when_the_client_is_built_from_it(env, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="agent.api.app")
    create_app(load_settings(), pool=FakePool(), portfolio_client=object())
    assert "portfolio read at" not in caplog.text

    create_app(load_settings(), pool=FakePool(), model_factory=lambda entry: None)
    assert "portfolio read at http://portfolio-api:8002." in caplog.text


def test_create_app_does_not_fetch_the_jwks_at_startup(env, monkeypatch):
    # A fetch at startup would make agent need auth up before it could start.
    from agent.api import app as app_module

    calls = []

    def recording_fetcher(url, **kwargs):
        def fetch():
            calls.append(url)
            raise AssertionError("fetched")

        return fetch

    monkeypatch.setattr(app_module, "http_fetcher", recording_fetcher)

    with TestClient(create_app(load_settings(), pool=FakePool())) as client:
        assert client.get("/health").status_code == 200

    assert calls == []


def test_lifespan_opens_the_pool_and_closes_it_on_shutdown(env):
    pool = FakePool()

    with TestClient(create_app(load_settings(), pool=pool)):
        assert pool.opened is True
        assert pool.closed is False

    assert pool.closed is True


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_interactive_docs_are_not_served(env, path):
    with TestClient(create_app(load_settings(), pool=FakePool())) as client:
        assert client.get(path).status_code == 404


def test_health_is_ok_when_the_schema_resolves(env):
    pool = FakePool(row=HEALTHY)

    with TestClient(create_app(load_settings(), pool=pool)) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_needs_no_credential(env):
    with TestClient(create_app(load_settings(), pool=FakePool())) as client:
        response = client.get("/health", headers={})

    assert response.status_code == 200


@pytest.mark.parametrize(
    "row",
    [
        (None, None, None, None, None, None),
        ("public", None, None, None, None, None),
        None,
        # The schema exists but a table doesn't: db init ran before PD-21, or failed partway.
        (
            "agent",
            "conversations",
            "messages",
            None,
            "model_calls",
            "consent_changes",
            "pedro_model_preferences",
            "pedro_preferences",
        ),
    ],
)
def test_health_is_503_when_the_schema_is_missing(env, row, caplog):
    # current_schema() is NULL when no schema on the search_path exists, and 'public' would mean
    # the role's own schema wasn't found first: either way `agent db init` hasn't run.
    pool = FakePool(row=row)

    with TestClient(create_app(load_settings(), pool=pool)) as client:
        response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "schema_missing"}
    assert any("agent db init" in r.getMessage() for r in caplog.records)


def test_health_is_503_when_the_database_is_unreachable(env):
    pool = FakePool(error=OSError("connection refused"))

    with TestClient(create_app(load_settings(), pool=pool)) as client:
        response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "database_unreachable"}


def test_openai_catalogue_entry_uses_the_app_cache_and_closes_on_shutdown(
    env, monkeypatch, fake_provider_key
):
    from dataclasses import replace

    from agent.models.adapters.openai import OpenAIOptions
    from agent.models.catalogue import load_catalogue
    from openai import AsyncOpenAI

    catalogue = load_catalogue(load_settings().model_catalogue)
    entry = replace(
        catalogue.default,
        id="openai:gpt-test",
        adapter="openai",
        provider="openai",
        model_name="gpt-test",
        options=OpenAIOptions(),
    )
    catalogue = replace(catalogue, entries={**catalogue.entries, entry.id: entry})
    monkeypatch.setenv("OPENAI_API_KEY", fake_provider_key)
    app = create_app(load_settings(), pool=FakePool(), catalogue=catalogue)

    with TestClient(app):
        model = app.state.chat.model_factory(entry)
        assert app.state.chat.model_factory(entry) is model
        assert isinstance(model.client, AsyncOpenAI)
        assert model.client.max_retries == 0
        assert not model.client.is_closed()

    assert model.client.is_closed()


def test_openai_persona_requires_credentials_at_startup(env, monkeypatch):
    from dataclasses import replace

    from agent.api import app as app_module
    from agent.models.catalogue import load_catalogue

    settings = load_settings()
    catalogue = load_catalogue(settings.model_catalogue)
    entry = replace(catalogue.default, id="openai:test", adapter="openai", provider="openai")
    catalogue = replace(catalogue, entries={**catalogue.entries, entry.id: entry})
    spec = app_module.pedro_spec()
    spec = replace(spec, model_policy=replace(spec.model_policy, models=(entry.id,)))
    monkeypatch.setattr(app_module, "pedro_spec", lambda: spec)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(SettingsError, match="OPENAI_API_KEY.*openai:test"):
        create_app(settings, pool=FakePool(), catalogue=catalogue)
