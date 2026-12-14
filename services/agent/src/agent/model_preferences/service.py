"""Read and update the optional model preference under the caller's row-level security."""

import logging
from uuid import UUID

from agent.db.session import user_transaction
from agent.model_preferences import repository
from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger(__name__)


class ModelPreferenceService:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def current(self, user_id: UUID) -> str | None:
        async with user_transaction(self._pool, user_id) as conn:
            return await repository.get(conn, user_id)

    async def save(self, user_id: UUID, model_id: str | None) -> None:
        async with user_transaction(self._pool, user_id) as conn:
            if model_id is None:
                await repository.clear(conn, user_id)
            else:
                await repository.upsert(conn, user_id, model_id)
        logger.info("pedro_model_preference_saved model=%s", model_id or "default")
