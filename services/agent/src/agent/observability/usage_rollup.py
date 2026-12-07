"""The consumption rollup `agent usage` reports: one row per group of model call attempts.

Derived from `model_calls`, never stored (.claude/rules/consumption.md, "Totals are derived").
"""

from dataclasses import dataclass
from decimal import Decimal

# How a rollup can be grouped. A run belongs to one user and one conversation, so only `day`
# can split a run: its calls are grouped by each call's `finished_at`.
GROUPS = ("day", "user", "conversation", "run")


@dataclass(frozen=True)
class RollupRow:
    key: object
    # Distinct runs with an attempt in this group: by day, a run whose calls straddle UTC
    # midnight counts on both days.
    runs: int
    model_calls: int
    failed_or_aborted_calls: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_usd: Decimal
    # Cache reads over all input, 0 when there's no input.
    cache_efficiency: Decimal
    # Only when grouped by run. `outcome` is None while the run is still running.
    outcome: str | None = None
    catalogue_model_id: str | None = None


@dataclass(frozen=True)
class UsageRollup:
    rows: tuple[RollupRow, ...]
    # Every pricing version a row in the window was priced with.
    pricing_versions: tuple[str, ...]
