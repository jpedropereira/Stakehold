"""`agent db init` and `agent serve`, with the database connection and uvicorn faked."""

import logging

import pytest
from agent import cli
from agent.db import init as db_init

_DB_URL = "postgresql://agent:pw@localhost:5435/app"  # pragma: allowlist secret
_ADMIN_URL = "postgresql://admin:pw@localhost:5435/app"  # pragma: allowlist secret


class _FakeCursor:
    """Answers the catalogue lookups from the connection's state, as Postgres would."""

    def __init__(self, conn):
        self._conn = conn
        self._last = ""

    def execute(self, sql, params=None):
        # Rendered, so a test can see the quoted identifiers the server would receive.
        self._last = sql.as_string(None) if hasattr(sql, "as_string") else sql
        self._conn.executed.append(self._last)

    def fetchone(self):
        conn = self._conn
        if "pg_namespace" in self._last:
            return (1,) if conn.schema_exists else None
        if "rolsuper" in self._last:
            return (conn.role_superuser, conn.role_bypassrls) if conn.role_exists else None
        if "pg_roles" in self._last:
            return (1,) if conn.role_exists else None
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeConnection:
    def __init__(self, *, role_exists, schema_exists, role_superuser, role_bypassrls):
        self.role_exists = role_exists
        self.schema_exists = schema_exists
        self.role_superuser = role_superuser
        self.role_bypassrls = role_bypassrls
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


def _fake_connections(
    monkeypatch,
    *,
    role_exists,
    schema_exists=None,
    role_superuser=False,
    role_bypassrls=False,
):
    opened = {}

    def fake_get_connection(url):
        conn = _FakeConnection(
            role_exists=role_exists,
            schema_exists=role_exists if schema_exists is None else schema_exists,
            role_superuser=role_superuser,
            role_bypassrls=role_bypassrls,
        )
        opened[url] = conn
        return conn

    monkeypatch.setattr(db_init, "get_connection", fake_get_connection)
    return opened


def _ddl(conn):
    return [s for s in conn.executed if s.startswith(("CREATE", "ALTER", "DROP"))]


def test_db_init_creates_the_role_and_schema_on_a_first_run(db_env, monkeypatch, capsys):
    opened = _fake_connections(monkeypatch, role_exists=False)

    exit_code = cli.main(["db", "init"])

    assert exit_code == 0
    assert capsys.readouterr().out.strip() == "role and schema 'agent' created"
    admin = opened[_ADMIN_URL]
    assert any('CREATE ROLE "agent"' in s for s in admin.executed)
    assert any('CREATE SCHEMA IF NOT EXISTS "agent"' in s for s in admin.executed)
    assert admin.committed is True


def test_db_init_says_so_when_role_and_schema_already_exist(db_env, monkeypatch, capsys):
    opened = _fake_connections(monkeypatch, role_exists=True)

    exit_code = cli.main(["db", "init"])

    assert exit_code == 0
    assert capsys.readouterr().out.strip() == "role and schema 'agent' already present"
    assert not any("CREATE ROLE" in s for s in opened[_ADMIN_URL].executed)


def test_db_init_says_it_recreated_a_missing_schema_for_an_existing_role(
    db_env, monkeypatch, capsys
):
    opened = _fake_connections(monkeypatch, role_exists=True, schema_exists=False)

    exit_code = cli.main(["db", "init"])

    assert exit_code == 0
    assert capsys.readouterr().out.strip() == "schema 'agent' created (role already existed)"
    assert any('CREATE SCHEMA IF NOT EXISTS "agent"' in s for s in opened[_ADMIN_URL].executed)


def test_db_init_only_connects_as_admin_and_closes_the_connection(db_env, monkeypatch):
    opened = _fake_connections(monkeypatch, role_exists=False)

    cli.main(["db", "init"])

    assert list(opened) == [_ADMIN_URL]
    assert opened[_ADMIN_URL].closed is True


@pytest.mark.parametrize("user", ["portfolio", "admin", "app_postgres_admin", "pedro"])
def test_db_init_refuses_a_role_other_than_agent(monkeypatch, capsys, user):
    # docs/schema.md names the role and schema `agent`. Any other name could be another tenant's
    # role or the instance's admin role, which db init would otherwise report as "already
    # present" and agent-api would then connect as.
    monkeypatch.setenv(
        "AGENT_DATABASE_URL", f"postgresql://{user}:pw@localhost/app"  # pragma: allowlist secret
    )
    monkeypatch.setenv("APP_POSTGRES_ADMIN_DATABASE_URL", _ADMIN_URL)
    opened = _fake_connections(monkeypatch, role_exists=True)

    exit_code = cli.main(["db", "init"])

    assert exit_code == 1
    assert "must be 'agent'" in capsys.readouterr().err
    assert opened == {}


def test_db_init_refuses_when_the_admin_url_names_the_agent_role(monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv(
        "APP_POSTGRES_ADMIN_DATABASE_URL",
        "postgresql://agent:pw@localhost:5435/app",  # pragma: allowlist secret
    )
    opened = _fake_connections(monkeypatch, role_exists=True)

    exit_code = cli.main(["db", "init"])

    assert exit_code == 1
    assert "admin" in capsys.readouterr().err
    assert opened == {}


@pytest.mark.parametrize("superuser, bypassrls", [(True, False), (False, True), (True, True)])
def test_db_init_refuses_an_existing_agent_role_with_elevated_rights(
    db_env, monkeypatch, capsys, superuser, bypassrls
):
    opened = _fake_connections(
        monkeypatch, role_exists=True, role_superuser=superuser, role_bypassrls=bypassrls
    )

    exit_code = cli.main(["db", "init"])

    assert exit_code == 1
    err = capsys.readouterr().err
    assert "'agent'" in err and ("superuser" in err or "BYPASSRLS" in err)
    assert _ddl(opened[_ADMIN_URL]) == []
    assert opened[_ADMIN_URL].closed is True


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


@pytest.mark.parametrize("command", [["db", "init"], ["serve"]])
@pytest.mark.parametrize("name", ["AGENT_API_PORT", "AGENT_POOL_MIN_SIZE", "AGENT_POOL_MAX_SIZE"])
def test_a_non_numeric_setting_is_one_line_and_exit_1(monkeypatch, capsys, command, name):
    monkeypatch.setenv("AGENT_DATABASE_URL", _DB_URL)
    monkeypatch.setenv(name, "80o3")

    exit_code = cli.main(command)

    assert exit_code == 1
    err = capsys.readouterr().err
    assert f"{name} must be an integer" in err
    assert "Traceback" not in err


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
