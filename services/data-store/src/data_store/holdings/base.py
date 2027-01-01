"""What a holdings provider must offer `pipeline.ingest_holdings`.

A provider turns a configured fund into a snapshot already in `etf_holdings`' columns
(`column_mapping.COLUMN_MAPPING`), so the pipeline saves every provider's lines the same way and
knows nothing of any provider's export format.
"""

from dataclasses import dataclass
from datetime import date
from typing import Protocol

import pandas as pd
from data_store.config_loader import FundConfig


@dataclass(frozen=True)
class HoldingsSnapshot:
    # One row per line, in COLUMN_MAPPING's columns: every line, cash and derivatives too.
    holdings: pd.DataFrame
    # The provider's own as-of date for the snapshot, or None when it gave none that parsed.
    report_date: date | None


class HoldingsSource(Protocol):
    def latest_report_date(self, fund: FundConfig) -> date | None:
        """The report date of the provider's current snapshot, found more cheaply than fetching
        it, or None when the provider can't say without a full fetch. The pipeline skips a fund
        whose current report is already stored."""

    def fetch(self, fund: FundConfig) -> HoldingsSnapshot:
        """The provider's current snapshot of `fund`. Raises when it can't be had."""
