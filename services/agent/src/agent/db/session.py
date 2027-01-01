"""One transaction as one user, on a pooled connection: how every service reaches agent's tables.

Row-level security (db/schema.sql) shows a connection only the rows of the user named by the
`app.user_id` setting. portfolio sets it once per connection, at session level, which is safe only
because nothing pools portfolio's connections. agent-api pools them, so the next request on the
same connection may be another user's. Here the setting is transaction-local
(`set_config(..., true)`): Postgres drops it when the transaction commits or rolls back, so it
can't outlive the unit of work it was set for, whatever happens to the connection afterwards.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from shared.db import aio


@asynccontextmanager
async def user_transaction(
    pool: AsyncConnectionPool, user_id: UUID
) -> AsyncIterator[AsyncConnection]:
    """A connection inside one transaction as `user_id`. Commits on success, rolls back on any
    exception or cancellation (`shared.db.aio.transaction`)."""
    async with pool.connection() as conn:
        async with aio.transaction(conn):
            await conn.execute("SELECT set_config('app.user_id', %s, true)", (str(user_id),))
            yield conn
