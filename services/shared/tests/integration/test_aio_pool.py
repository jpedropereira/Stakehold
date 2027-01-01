import os
import uuid

import anyio
import psycopg
import pytest
from psycopg import sql
from shared.db import aio

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


def _database_url():
    # shared has no database of its own. app-postgres is where agent, the first async consumer,
    # will live. Every test works inside its own scratch schema, so no other suite's tables are
    # read, written or truncated.
    return os.environ["APP_POSTGRES_ADMIN_DATABASE_URL"]


@pytest.fixture
def schema():
    # A hex suffix only, so the name is safe to interpolate into the test's own SQL below.
    name = f"shared_aio_test_{uuid.uuid4().hex}"
    with psycopg.connect(_database_url(), autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
    yield name
    with psycopg.connect(_database_url(), autocommit=True) as conn:
        conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))


@pytest.fixture
async def pool():
    pool = aio.connection_pool(_database_url(), min_size=1, max_size=2)
    await pool.open(wait=True)
    try:
        yield pool
    finally:
        await pool.close()


async def _tables(conn, schema):
    cur = await conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = %s"
        " ORDER BY table_name",
        (schema,),
    )
    return [row[0] for row in await cur.fetchall()]


async def test_apply_schema_creates_the_tables_in_the_file(pool, schema, tmp_path):
    schema_path = tmp_path / "schema.sql"
    schema_path.write_text(f"CREATE TABLE {schema}.widgets (id INT PRIMARY KEY);")

    async with pool.connection() as conn:
        await aio.apply_schema(conn, schema_path)

    async with pool.connection() as conn:
        assert await _tables(conn, schema) == ["widgets"]


async def test_failed_apply_schema_leaves_nothing_behind_and_connection_usable(
    pool, schema, tmp_path
):
    schema_path = tmp_path / "schema.sql"
    # A runtime error, not a syntax error: Postgres parses the whole string before running any of
    # it, so a syntax error would stop the first CREATE from ever running. Here it does run, and
    # only the rollback can undo it.
    schema_path.write_text(
        f"CREATE TABLE {schema}.widgets (id INT); CREATE TABLE {schema}.widgets (id INT);"
    )

    async with pool.connection() as conn:
        with pytest.raises(psycopg.errors.DuplicateTable):
            await aio.apply_schema(conn, schema_path)

        assert await _tables(conn, schema) == []


async def test_committed_transaction_is_visible_from_another_connection(pool, schema):
    async with pool.connection() as conn:
        await conn.execute(f"CREATE TABLE {schema}.widgets (id INT)")
        await conn.commit()

        async with aio.transaction(conn):
            await conn.execute(f"INSERT INTO {schema}.widgets VALUES (1)")

        # Checked while `conn` is still checked out: the pool's own commit-on-return mustn't be
        # what makes the row visible.
        async with pool.connection() as other:
            cur = await other.execute(f"SELECT id FROM {schema}.widgets")
            assert await cur.fetchall() == [(1,)]


async def test_rolled_back_transaction_leaves_no_row_and_connection_usable(pool, schema):
    async with pool.connection() as conn:
        await conn.execute(f"CREATE TABLE {schema}.widgets (id INT PRIMARY KEY)")
        await conn.commit()

        with pytest.raises(psycopg.errors.UniqueViolation):
            async with aio.transaction(conn):
                await conn.execute(f"INSERT INTO {schema}.widgets VALUES (1)")
                await conn.execute(f"INSERT INTO {schema}.widgets VALUES (1)")

        # Without the rollback, this would fail with InFailedSqlTransaction.
        cur = await conn.execute(f"SELECT count(*) FROM {schema}.widgets")
        assert await cur.fetchone() == (0,)


async def test_cancelled_transaction_is_rolled_back_not_committed_later(pool, schema):
    async with pool.connection() as conn:
        await conn.execute(f"CREATE TABLE {schema}.widgets (id INT)")
        await conn.commit()

        with anyio.move_on_after(0.1):
            async with aio.transaction(conn):
                await conn.execute(f"INSERT INTO {schema}.widgets VALUES (1)")
                await anyio.sleep(1)

        async with aio.transaction(conn):
            await conn.execute(f"INSERT INTO {schema}.widgets VALUES (2)")

    async with pool.connection() as other:
        cur = await other.execute(f"SELECT id FROM {schema}.widgets ORDER BY id")
        assert await cur.fetchall() == [(2,)]


async def test_a_query_waiting_in_postgres_does_not_block_the_event_loop(pool):
    # The waiting query can only finish if the event loop keeps running while it waits: the main
    # task has to see it waiting and release the lock it waits on. A driver that blocked the loop
    # would never get there, and the statement_timeout turns that hang into a failure.
    key = uuid.uuid4().int & 0x7FFFFFFF

    async with pool.connection() as holder, pool.connection() as waiter:
        await holder.execute("SELECT pg_advisory_lock(%s)", (key,))
        await waiter.execute("SET statement_timeout = '5s'")
        waiter_pid = waiter.info.backend_pid

        async def wait_for_lock():
            await waiter.execute("SELECT pg_advisory_lock(%s)", (key,))
            await waiter.execute("SELECT pg_advisory_unlock(%s)", (key,))

        async with anyio.create_task_group() as tg:
            tg.start_soon(wait_for_lock)
            with anyio.fail_after(5):
                while True:
                    cur = await holder.execute(
                        "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s",
                        (waiter_pid,),
                    )
                    if (await cur.fetchone()) == ("Lock",):
                        break
                    await anyio.sleep(0.01)
            await holder.execute("SELECT pg_advisory_unlock(%s)", (key,))
