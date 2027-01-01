"""Reads the consumption rollup across users, in one read-only transaction.

It's the cross-user path (`agent_cross_user`, which bypasses row-level security), so it opens
its own pool on that URL rather than `db.session.user_transaction`: there's no one user to set
`app.user_id` to. The role can only read runs and model_calls, and the transaction is read-only
as well. Sync, through `shared.db.pool`: its caller is a CLI with no event loop.
"""

from datetime import datetime
from uuid import UUID

from agent.observability import usage_rollup_repository as repository
from agent.observability.usage_rollup import GROUPS, RollupRow, UsageRollup
from shared.db.pool import connection_pool


def read_rollup(
    database_url: str, group: str, user: UUID | None, start: datetime, end: datetime
) -> UsageRollup:
    if group not in GROUPS:
        raise ValueError(f"unknown group {group!r}")
    with connection_pool(database_url) as pool:
        with pool.connection() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            rows = repository.rollup_rows(conn, group=group, user=user, start=start, end=end)
    versions = sorted({version for row in rows for version in row[-1]})
    return UsageRollup(
        rows=tuple(RollupRow(*row[:-1]) for row in rows), pricing_versions=tuple(versions)
    )
