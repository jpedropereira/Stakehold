from datetime import date
from typing import Protocol

import pandas as pd


class FxRateSource(Protocol):
    name: str  # stamped into fx_rates.source by the repository
    # These three mean the same as on MarketDataSource (market_data/base.py), for pairs.
    unreachable: set[tuple[str, str]]
    errored: set[tuple[str, str]]
    wait_budget_seconds: float

    def fetch(self, pairs: list[tuple[str, str]], start_date: date, end_date: date) -> pd.DataFrame:
        """Long-form rows: base_currency, quote_currency, rate_date, rate."""
        ...
