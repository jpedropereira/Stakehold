"""ensure_role_and_schema's and ensure_cross_user_role's statements, against a fake admin
connection. The real DDL runs in portfolio's and agent's integration test_db_init.py, which go
through these helpers."""

from shared.db.roles import ensure_cross_user_role, ensure_role_and_schema


class _FakeCursor:
    def __init__(self, role_exists):
        self._role_exists = role_exists
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append(str(sql))

    def fetchone(self):
        return (1,) if self._role_exists else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeConnection:
    def __init__(self, role_exists):
        self._role_exists = role_exists
        self.cursors = []
        self.committed = False

    def cursor(self):
        cur = _FakeCursor(self._role_exists)
        self.cursors.append(cur)
        return cur

    def commit(self):
        self.committed = True

    def rollback(self):
        pass


def _statements(conn):
    return [s for cur in conn.cursors for s in cur.executed]


def test_creates_the_role_when_missing_then_the_schema():
    admin_conn = _FakeConnection(role_exists=False)

    ensure_role_and_schema(admin_conn, "agent", "secret")

    statements = _statements(admin_conn)
    assert any("CREATE ROLE" in s for s in statements)
    assert any("CREATE SCHEMA" in s and "AUTHORIZATION" in s for s in statements)
    assert admin_conn.committed is True


def test_skips_create_role_when_the_role_already_exists():
    admin_conn = _FakeConnection(role_exists=True)

    ensure_role_and_schema(admin_conn, "agent", "secret")

    statements = _statements(admin_conn)
    assert not any("CREATE ROLE" in s for s in statements)
    assert any("CREATE SCHEMA" in s for s in statements)
    assert admin_conn.committed is True


def test_reports_whether_it_created_the_role():
    assert ensure_role_and_schema(_FakeConnection(role_exists=False), "agent", "secret") is True
    assert ensure_role_and_schema(_FakeConnection(role_exists=True), "agent", "secret") is False


def test_turns_statement_logging_off_before_the_password_is_sent():
    admin_conn = _FakeConnection(role_exists=False)

    ensure_role_and_schema(admin_conn, "agent", "secret")

    statements = _statements(admin_conn)
    log_off = next(i for i, s in enumerate(statements) if "log_statement = 'none'" in s)
    create_role = next(i for i, s in enumerate(statements) if "CREATE ROLE" in s)
    assert log_off < create_role


def test_a_missing_cross_user_role_is_created_able_to_bypass_rls():
    admin_conn = _FakeConnection(role_exists=False)

    ensure_cross_user_role(admin_conn, "agent_cross_user", "pw", "agent")

    create = [s for s in _statements(admin_conn) if "CREATE ROLE" in s]
    assert len(create) == 1
    assert "LOGIN BYPASSRLS" in create[0]
    assert "agent_cross_user" in create[0]
    assert admin_conn.committed is True


def test_an_existing_cross_user_role_is_not_created_again():
    admin_conn = _FakeConnection(role_exists=True)

    ensure_cross_user_role(admin_conn, "agent_cross_user", "pw", "agent")

    assert not any("CREATE ROLE" in s for s in _statements(admin_conn))


def test_the_cross_user_role_searches_the_service_schema():
    # It has no like-named schema of its own, so unqualified table names need this.
    admin_conn = _FakeConnection(role_exists=True)

    ensure_cross_user_role(admin_conn, "agent_cross_user", "pw", "agent")

    search_path = [s for s in _statements(admin_conn) if "search_path" in s]
    assert len(search_path) == 1
    assert "'agent'" in search_path[0] or '"agent"' in search_path[0]


def test_cross_user_role_turns_statement_logging_off_before_the_password_is_sent():
    admin_conn = _FakeConnection(role_exists=False)

    ensure_cross_user_role(admin_conn, "agent_cross_user", "pw", "agent")

    statements = _statements(admin_conn)
    log_off = next(i for i, s in enumerate(statements) if "log_statement = 'none'" in s)
    create_role = next(i for i, s in enumerate(statements) if "CREATE ROLE" in s)
    assert log_off < create_role
