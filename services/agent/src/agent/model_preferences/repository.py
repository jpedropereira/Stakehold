"""SQL for the current model preference. The service owns the transaction."""

from uuid import UUID

from psycopg import AsyncConnection


async def get(conn: AsyncConnection, user_id: UUID) -> str | None:
    cursor = await conn.execute(
        "SELECT catalogue_model_id FROM pedro_model_preferences WHERE user_id = %s",
        (user_id,),
    )
    row = await cursor.fetchone()
    return None if row is None else row[0]


async def upsert(conn: AsyncConnection, user_id: UUID, model_id: str) -> None:
    await conn.execute(
        "INSERT INTO pedro_model_preferences (user_id, catalogue_model_id) VALUES (%s, %s) "
        "ON CONFLICT (user_id) DO UPDATE SET catalogue_model_id = EXCLUDED.catalogue_model_id",
        (user_id, model_id),
    )


async def clear(conn: AsyncConnection, user_id: UUID) -> None:
    await conn.execute("DELETE FROM pedro_model_preferences WHERE user_id = %s", (user_id,))
