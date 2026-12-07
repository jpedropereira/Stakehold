"""SQL for the consumption rollup. Nothing here opens a connection or a transaction: the service
owns both."""

from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg import Connection

# Fixed SQL per group: the group name picks one of these, never text from the caller.
_KEYS = {
    "day": "(calls.finished_at AT TIME ZONE 'UTC')::date",
    "user": "calls.user_id",
    "conversation": "runs.conversation_id",
    "run": "calls.run_id",
}


def rollup_rows(
    conn: Connection, *, group: str, user: UUID | None, start: datetime, end: datetime
) -> list[tuple[Any, ...]]:
    """One row per group of attempts finished in [start, end): the key, the counts, cost, cache
    efficiency, `outcome` and `catalogue_model_id` when grouped by run, and last the group's
    distinct pricing versions."""
    key = _KEYS[group]
    details = ", runs.outcome, runs.catalogue_model_id" if group == "run" else ""
    return conn.execute(
        f"""
        SELECT {key}, count(DISTINCT calls.run_id), count(*),
               count(*) FILTER (WHERE calls.status IN ('error', 'aborted')),
               sum(calls.input_tokens), sum(calls.output_tokens),
               sum(calls.cache_read_tokens), sum(calls.cache_write_tokens),
               sum(calls.cost_usd),
               coalesce(round(sum(calls.cache_read_tokens)::numeric /
                   nullif(sum(calls.input_tokens) + sum(calls.cache_read_tokens) +
                          sum(calls.cache_write_tokens), 0), 6), 0){details},
               array_agg(DISTINCT calls.pricing_version ORDER BY calls.pricing_version)
        FROM model_calls AS calls JOIN runs ON runs.id = calls.run_id
        WHERE calls.finished_at >= %s AND calls.finished_at < %s
          AND (%s::uuid IS NULL OR calls.user_id = %s)
        GROUP BY {key}{details}
        ORDER BY {key}
        """,
        (start, end, user, user),
    ).fetchall()
