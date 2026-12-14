"""Read and save Pedro's settings in the caller's transaction."""

from uuid import UUID

from agent.db.session import user_transaction
from agent.preferences import repository
from agent.preferences.language import ReplyLanguage
from psycopg_pool import AsyncConnectionPool


class PreferenceService:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def get(self, user_id: UUID) -> ReplyLanguage:
        async with user_transaction(self._pool, user_id) as conn:
            return await repository.get(conn, user_id)

    async def save(self, user_id: UUID, language: ReplyLanguage) -> None:
        async with user_transaction(self._pool, user_id) as conn:
            await repository.save(conn, user_id, language)
