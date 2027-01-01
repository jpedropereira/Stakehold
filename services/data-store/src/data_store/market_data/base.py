from datetime import date
from typing import Protocol

import pandas as pd


class MarketDataSource(Protocol):
    name: str  # stamped into raw_market_data.source by the repository
    # The tickers the latest fetch() got no answer for: a network failure or a rate limit that
    # outlasted its retries. Like one the provider has no data for, each is simply absent from
    # the frame, so this is how a caller tells them apart. Replaced on every fetch().
    unreachable: set[str]
    # The same, for an unexpected error: a bug, or an answer in a shape we don't handle.
    errored: set[str]
    # How long fetch() may still pause, in total, for a rate limit to clear. Each fetch() takes
    # what it used off it. Starts at 0, so nothing waits for minutes unless its caller allows it.
    wait_budget_seconds: float

    def fetch(self, tickers: list[str], start_date: date, end_date: date) -> pd.DataFrame:
        """Long-form rows: ticker, price_date, open, high, low, close, adj_close, volume,
        dividends, stock_splits."""
        ...
