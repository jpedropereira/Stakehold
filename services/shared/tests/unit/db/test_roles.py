"""ensure_role_and_schema's statements, against a fake admin connection. The real DDL runs in
portfolio's integration test_db_init.py, which goes through this helper."""

from shared.db.roles import ensure_role_and_schema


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
