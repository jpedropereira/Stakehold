"""The consent service: record a user's choice, and read the one in force.

The log is append-only (docs/schema.md, `consent_changes`), so a past run's `consent_change_id`
always names exactly what the user had agreed to when it ran.
"""

import logging
from typing import Any
from uuid import UUID

from agent.consent import repository
from agent.consent.domain import TEXT_VERSION_MAX, ConsentChange, Policy
from agent.db.session import user_transaction
from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger(__name__)


class ConsentService:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def record_change(
        self, user_id: UUID, policy: Policy, *, text_version: str
    ) -> ConsentChange:
        """`text_version` is the version of the consent text the user was shown."""
        policy = Policy(policy)
        if not text_version or len(text_version) > TEXT_VERSION_MAX:
            raise ValueError(f"text_version must be 1 to {TEXT_VERSION_MAX} characters")
        async with user_transaction(self._pool, user_id) as conn:
            row = await repository.insert_change(
                conn, user_id=user_id, policy=policy.value, text_version=text_version
            )
        change = _change(row)
        logger.info("consent_changed change=%s policy=%s", change.id, change.policy.value)
        return change

    async def current(self, user_id: UUID) -> ConsentChange | None:
        """The change in force, or None when the user has never chosen."""
        async with user_transaction(self._pool, user_id) as conn:
            row = await repository.latest_change(conn, user_id=user_id)
        return None if row is None else _change(row)

    async def current_policy(self, user_id: UUID) -> Policy:
        change = await self.current(user_id)
        return Policy.OFF if change is None else change.policy


def _change(row: dict[str, Any]) -> ConsentChange:
    return ConsentChange(
        id=row["id"],
        user_id=row["user_id"],
        policy=Policy(row["policy"]),
        text_version=row["text_version"],
        set_at=row["set_at"],
    )
