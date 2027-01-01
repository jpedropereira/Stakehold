"""SQL for `consent_changes`. Nothing here commits: the service owns the transaction. The table
has no UPDATE or DELETE policy, so there is no query for either."""

from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import dict_row

_COLUMNS = "id, user_id, policy, text_version, set_at"


async def insert_change(
    conn: AsyncConnection, *, user_id: UUID, policy: str, text_version: str
) -> dict[str, Any]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"INSERT INTO consent_changes (user_id, policy, text_version) VALUES (%s, %s, %s) "
            f"RETURNING {_COLUMNS}",
            (user_id, policy, text_version),
        )
        return await cur.fetchone()


async def latest_change(conn: AsyncConnection, *, user_id: UUID) -> dict[str, Any] | None:
    """The row in force: the latest by `set_at`, with `id` breaking a tie (the index's order)."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_COLUMNS} FROM consent_changes WHERE user_id = %s "
            "ORDER BY set_at DESC, id DESC LIMIT 1",
            (user_id,),
        )
        return await cur.fetchone()
