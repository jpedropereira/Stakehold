import anyio
import pytest
from shared.db import aio

pytestmark = pytest.mark.anyio


class FakeCursor:
    def __init__(self, executed, error=None):
        self._executed = executed
        self._error = error

    async def execute(self, sql):
        if self._error is not None:
            raise self._error
        self._executed.append(sql)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeConnection:
    def __init__(self, error=None):
        self.executed = []
        self.committed = False
        self.rolled_back = False
        self._error = error

    def cursor(self):
        return FakeCursor(self.executed, self._error)

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled_back = True


async def test_connection_pool_is_created_closed():
    pool = aio.connection_pool("postgresql://user:pass@localhost/db", min_size=1, max_size=5)

    assert pool.closed is True


async def test_connection_pool_passes_size_bounds():
    pool = aio.connection_pool("postgresql://user:pass@localhost/db", min_size=2, max_size=7)

    assert pool.min_size == 2
    assert pool.max_size == 7


async def test_transaction_commits_on_success():
    conn = FakeConnection()

    async with aio.transaction(conn):
        pass

    assert conn.committed is True
    assert conn.rolled_back is False


async def test_transaction_rolls_back_and_reraises_on_exception():
    conn = FakeConnection()

    with pytest.raises(RuntimeError, match="boom"):
        async with aio.transaction(conn):
            raise RuntimeError("boom")

    assert conn.rolled_back is True
    assert conn.committed is False


async def test_transaction_rolls_back_when_cancelled():
    # Cancellation raises CancelledError, a BaseException, not an Exception. Without a rollback
    # the cancelled work stays pending and the next commit on the connection would keep it.
    conn = FakeConnection()

    with anyio.move_on_after(0.01):
        async with aio.transaction(conn):
            await anyio.sleep(1)

    assert conn.rolled_back is True
    assert conn.committed is False


async def test_apply_schema_executes_file_contents_and_commits(tmp_path):
    schema_path = tmp_path / "schema.sql"
    schema_path.write_text("CREATE TABLE foo (id INT);")
    conn = FakeConnection()

    await aio.apply_schema(conn, schema_path)

    assert conn.executed == ["CREATE TABLE foo (id INT);"]
    assert conn.committed is True


async def test_apply_schema_rolls_back_on_failure(tmp_path):
    schema_path = tmp_path / "schema.sql"
    schema_path.write_text("NOT VALID SQL;")
    conn = FakeConnection(error=RuntimeError("syntax error"))

    with pytest.raises(RuntimeError):
        await aio.apply_schema(conn, schema_path)

    assert conn.rolled_back is True
    assert conn.committed is False
