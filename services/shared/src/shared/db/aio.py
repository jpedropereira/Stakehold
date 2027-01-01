"""Async counterparts of `shared.db.connection` and `shared.db.pool`, for `async def` services.

Same names as the sync API, so a caller writes `from shared.db import aio` and the `aio.` prefix
marks every call that awaits the database. A sync call inside an `async def` route blocks the
event loop for every other request; psycopg 3's async driver doesn't.

There is no `get_connection` here: one-shot jobs and CLIs stay sync, and request-serving services
take connections from the pool.
"""

from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from psycopg_pool import AsyncConnectionPool


def connection_pool(
    database_url: str, *, min_size: int = 1, max_size: int = 10
) -> AsyncConnectionPool:
    """Build a pool, closed. The caller opens it in its own lifespan and closes it on shutdown.

    Created closed (`open=False`) for the same reason as the sync pool: the lifespan decides when
    the first connection attempt happens, with `await pool.open(wait=True)`. An async pool also
    can't open in its constructor without a running event loop, and psycopg_pool deprecates it.
    """
    return AsyncConnectionPool(database_url, min_size=min_size, max_size=max_size, open=False)


@asynccontextmanager
async def transaction(conn):
    """Commit on success, rollback on any exception.

    As with the sync `transaction`: a failed statement leaves Postgres's transaction aborted, and
    every later statement on this connection fails until something rolls it back.

    Unlike the sync one, it catches `BaseException`. A cancelled task raises `CancelledError`,
    which isn't an `Exception`. Without a rollback, the cancelled work would stay pending and the
    next commit on this connection would keep it, including the pool's own commit when a
    `pool.connection()` block exits cleanly. The rollback is shielded, because under a cancel
    scope every await after a cancellation is cancelled too.
    """
    try:
        yield
        await conn.commit()
    except BaseException:
        with anyio.CancelScope(shield=True):
            await conn.rollback()
        raise


async def apply_schema(conn, schema_path: Path) -> None:
    """Run a schema file inside one transaction.

    The file is read synchronously: it is one small local file, read once at startup, so it isn't
    worth a thread hop.
    """
    sql = schema_path.read_text()
    async with transaction(conn):
        async with conn.cursor() as cur:
            await cur.execute(sql)
