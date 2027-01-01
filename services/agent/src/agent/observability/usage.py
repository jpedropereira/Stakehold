"""The `UsageRecorder` port the runner reports each model-call attempt to.

Each driver passes its own implementation: the API a Postgres-backed one that writes a
`model_calls` row per attempt (PD-21/PD-23), the eval harness an in-memory one that sums cost
against its ceiling. The runner never knows which (docs/observability.md, "Recording consumption").
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from agent.models.types import AttemptStatus, StopReason, Usage


@dataclass(frozen=True)
class UsageRecord:
    """One attempt, with the fields `model_calls` holds (docs/schema.md)."""

    run_id: int
    user_id: UUID
    step: int
    attempt: int
    catalogue_model_id: str
    provider_model: str
    usage: Usage
    cost_usd: Decimal
    pricing_version: str
    status: AttemptStatus
    stop_reason: StopReason | None
    latency_ms: int
    started_at: datetime
    finished_at: datetime
    # The `chat` span's ids, or None when tracing is off.
    trace_id: bytes | None
    span_id: bytes | None


class UsageRecorder(Protocol):
    async def record(self, record: UsageRecord) -> None:
        """Store one attempt as it finishes. A failure here must not end the run: the runner logs
        it and carries on."""
        ...


class InMemoryUsageRecorder:
    def __init__(self) -> None:
        self.records: list[UsageRecord] = []

    async def record(self, record: UsageRecord) -> None:
        self.records.append(record)

    @property
    def total_cost_usd(self) -> Decimal:
        return sum((r.cost_usd for r in self.records), Decimal(0))
