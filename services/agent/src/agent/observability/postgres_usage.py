"""The `UsageRecorder` agent-api gives the runner: one `model_calls` row per attempt.

Each row is written as its attempt finishes, in its own short transaction, so a crash later in
the run can't lose calls already paid for (.claude/rules/consumption.md). A failed write is
logged as a warning and swallowed: recording must never end a run (docs/observability.md,
"Recording consumption"). The warning names the attempt, never content.
"""

import logging

from agent.db.session import user_transaction
from agent.observability.usage import UsageRecord
from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger(__name__)

_INSERT = (
    "INSERT INTO model_calls (run_id, user_id, trace_id, span_id, step, attempt, "
    "catalogue_model_id, provider_model, input_tokens, output_tokens, cache_read_tokens, "
    "cache_write_tokens, cache_write_1h_tokens, cost_usd, pricing_version, status, stop_reason, "
    "latency_ms, started_at, finished_at) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


class PostgresUsageRecorder:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def record(self, record: UsageRecord) -> None:
        usage = record.usage
        try:
            async with user_transaction(self._pool, record.user_id) as conn:
                await conn.execute(
                    _INSERT,
                    (
                        record.run_id,
                        record.user_id,
                        record.trace_id,
                        record.span_id,
                        record.step,
                        record.attempt,
                        record.catalogue_model_id,
                        record.provider_model,
                        usage.input_tokens,
                        usage.output_tokens,
                        usage.cache_read_tokens,
                        usage.cache_write_tokens,
                        usage.cache_write_1h_tokens,
                        record.cost_usd,
                        record.pricing_version,
                        record.status.value,
                        None if record.stop_reason is None else record.stop_reason.value,
                        record.latency_ms,
                        record.started_at,
                        record.finished_at,
                    ),
                )
        except Exception as exc:
            # The exception's type only: its message can quote the row.
            logger.warning(
                "usage_record_failed run=%s step=%d attempt=%d cost_usd=%s error=%s",
                record.run_id,
                record.step,
                record.attempt,
                record.cost_usd,
                type(exc).__name__,
            )
