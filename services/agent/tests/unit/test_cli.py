"""`agent db init` and `agent serve`, with the database connection and uvicorn faked."""

import logging

import pytest
from agent import cli
from agent.db import init as db_init

_DB_URL = "postgresql://agent:pw@localhost:5435/app"  # pragma: allowlist secret
_ADMIN_URL = "postgresql://admin:pw@localhost:5435/app"  # pragma: allowlist secret


class _FakeCursor:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=None):
        # Rendered, so a test can see the quoted identifiers the server would receive.
        self._conn.executed.append(sql.as_string(None) if hasattr(sql, "as_string") else sql)

    def fetchone(self):
        return (1,) if self._conn.role_exists else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeConnection:
    def __init__(self, role_exists):
        self.role_exists = role_exists
        self.executed = []
        self.committed = False
        self.closed = False

    def cursor(self):
        return _FakeCursor(self)

    def commit(self):
        self.committed = True

    def rollback(self):
        pass

    def close(self):
        self.closed = True


@pytest.fixture
def db_env(monkeypatch):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv("APP_POSTGRES_ADMIN_DATABASE_URL", _ADMIN_URL)


def _fake_connections(monkeypatch, *, role_exists):
    opened = {}

    def fake_get_connection(url):
        conn = _FakeConnection(role_exists)
        opened[url] = conn
        return conn

    monkeypatch.setattr(db_init, "get_connection", fake_get_connection)
    return opened


def test_db_init_creates_the_role_and_schema_on_a_first_run(db_env, monkeypatch, capsys):
    opened = _fake_connections(monkeypatch, role_exists=False)

    exit_code = cli.main(["db", "init"])

    assert exit_code == 0
    assert capsys.readouterr().out.strip() == "role and schema 'agent' created"
    admin = opened[_ADMIN_URL]
    assert any('CREATE ROLE "agent"' in s for s in admin.executed)
    assert any('CREATE SCHEMA IF NOT EXISTS "agent"' in s for s in admin.executed)
    assert admin.committed is True


def test_db_init_says_so_when_the_role_already_exists(db_env, monkeypatch, capsys):
    opened = _fake_connections(monkeypatch, role_exists=True)

    exit_code = cli.main(["db", "init"])

    assert exit_code == 0
    assert capsys.readouterr().out.strip() == "role and schema 'agent' already present"
    assert not any("CREATE ROLE" in s for s in opened[_ADMIN_URL].executed)


def test_db_init_only_connects_as_admin_and_closes_the_connection(db_env, monkeypatch):
    opened = _fake_connections(monkeypatch, role_exists=False)

    cli.main(["db", "init"])

    assert list(opened) == [_ADMIN_URL]
    assert opened[_ADMIN_URL].closed is True


def test_db_init_takes_the_role_from_the_database_url(monkeypatch, capsys):
    monkeypatch.setenv(
        "AGENT_DATABASE_URL", "postgresql://pedro_dev:pw@localhost/app"  # pragma: allowlist secret
    )
    monkeypatch.setenv("APP_POSTGRES_ADMIN_DATABASE_URL", _ADMIN_URL)
    opened = _fake_connections(monkeypatch, role_exists=False)

    cli.main(["db", "init"])

    assert any('CREATE ROLE "pedro_dev"' in s for s in opened[_ADMIN_URL].executed)
    assert "role and schema 'pedro_dev' created" in capsys.readouterr().out


def test_db_init_logs_its_start_and_outcome(db_env, monkeypatch, caplog):
    _fake_connections(monkeypatch, role_exists=False)
    caplog.set_level(logging.INFO, logger="agent")

    cli.main(["db", "init"])

    messages = [r.getMessage() for r in caplog.records]
    start = next(i for i, m in enumerate(messages) if "ensuring role and schema" in m)
    done = next(i for i, m in enumerate(messages) if "created" in m and i > start)
    assert start < done


def test_db_init_without_the_admin_url_fails_and_connects_nowhere(monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    opened = _fake_connections(monkeypatch, role_exists=False)

    exit_code = cli.main(["db", "init"])

    assert exit_code == 1
    assert "APP_POSTGRES_ADMIN_DATABASE_URL is not set" in capsys.readouterr().err
    assert opened == {}


def test_db_init_without_the_database_url_fails(monkeypatch, capsys):
    monkeypatch.setenv("APP_POSTGRES_ADMIN_DATABASE_URL", _ADMIN_URL)

    exit_code = cli.main(["db", "init"])

    assert exit_code == 1
    assert "AGENT_DATABASE_URL is not set" in capsys.readouterr().err


def test_db_init_error_output_never_carries_a_password(monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)

    cli.main(["db", "init"])

    captured = capsys.readouterr()
    assert ":pw@" not in captured.out + captured.err


def test_serve_runs_uvicorn_with_the_configured_host_and_port(monkeypatch):
    import uvicorn
    from agent.api import app as app_module

    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv("AGENT_API_HOST", "127.0.0.1")
    monkeypatch.setenv("AGENT_API_PORT", "9003")
    sentinel = object()
    built_with = []
    monkeypatch.setattr(
        app_module, "create_app", lambda settings: built_with.append(settings) or sentinel
    )
    runs = []
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port: runs.append((app, host, port)))

    exit_code = cli.main(["serve"])

    assert exit_code == 0
    assert runs == [(sentinel, "127.0.0.1", 9003)]
    assert built_with[0].database_url == _DB_URL
