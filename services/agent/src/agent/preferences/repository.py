"""SQL for Pedro's per-user preference."""

from uuid import UUID

from agent.preferences.language import ReplyLanguage
from psycopg import AsyncConnection


async def get(conn: AsyncConnection, user_id: UUID) -> ReplyLanguage:
    cursor = await conn.execute(
        "SELECT reply_language FROM pedro_preferences WHERE user_id = %s", (user_id,)
    )
    row = await cursor.fetchone()
    return ReplyLanguage.ENGLISH if row is None else ReplyLanguage(row[0])


async def save(conn: AsyncConnection, user_id: UUID, language: ReplyLanguage) -> None:
    await conn.execute(
        "INSERT INTO pedro_preferences (user_id, reply_language) VALUES (%s, %s) "
        "ON CONFLICT (user_id) DO UPDATE SET reply_language = EXCLUDED.reply_language",
        (user_id, language.value),
    )
