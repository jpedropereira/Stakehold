"""The cross-user role's grants, at the level a fake cursor can check. Creating the role is
shared.db.roles.ensure_cross_user_role, tested in shared.
That Postgres then enforces it -- the role reads every user and writes nothing -- is proven
against a live database in tests/integration/test_row_level_security.py."""

from portfolio.db.roles import grant_cross_user_reads


class _Cursor:
    def __init__(self, role_exists):
        self._role_exists = role_exists
        self.executed = []

    def execute(self, statement, params=None):
        self.executed.append(statement)

    def fetchone(self):
        return (1,) if self._role_exists else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Connection:
    def __init__(self, role_exists=False):
        self.cursor_ = _Cursor(role_exists)
        self.committed = False

    def cursor(self):
        return self.cursor_

    def commit(self):
        self.committed = True

    def rollback(self):
        pass


def _statements(conn):
    return [
        statement if isinstance(statement, str) else repr(statement)
        for statement in conn.cursor_.executed
    ]


def test_the_cross_user_role_is_granted_select_and_nothing_else():
    conn = _Connection()

    grant_cross_user_reads(conn, "portfolio_cross_user", "portfolio")

    grants = [s for s in _statements(conn) if "GRANT" in s]
    assert any("USAGE ON SCHEMA" in s for s in grants)
    table_grant = next(s for s in grants if "ON SCHEMA" not in s)
    assert "GRANT SELECT ON" in table_grant
    for table in ("accounts", "transactions", "position_snapshots", "ticker_mappings"):
        assert table in table_grant
    assert "return_snapshots" not in table_grant
    for verb in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
        assert not any(verb in s for s in grants)
    assert conn.committed is True
