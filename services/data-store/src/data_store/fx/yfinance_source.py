from datetime import date

import pandas as pd
import yfinance as yf
from data_store.yfinance_retry import fetch_each

_OUTPUT_COLUMNS = ["base_currency", "quote_currency", "rate_date", "rate"]

# Caps concurrent Ticker.history() calls per fetch() invocation -- same rationale as
# market_data/yfinance_source.py's _MAX_WORKERS, and there are far fewer pairs than tickers in
# practice, so this ceiling is rarely the binding constraint.
_MAX_WORKERS = 10


def _ticker_for(base: str, quote: str) -> str:
    return f"{base}{quote}=X"


def _reshape_one(base: str, quote: str, data: pd.DataFrame) -> pd.DataFrame:
    reshaped = data.reset_index().rename(columns={"Date": "rate_date", "Close": "rate"})
    reshaped["base_currency"] = base
    reshaped["quote_currency"] = quote
    reshaped["rate_date"] = pd.to_datetime(reshaped["rate_date"]).dt.date
    # A day with no quoted close is not a real observation -- FX has no OHLC-all-missing vs.
    # volume-only-missing distinction to preserve the way market_data does, since only Close is
    # kept here.
    reshaped = reshaped.dropna(subset=["rate"])
    return reshaped[_OUTPUT_COLUMNS]


def _empty_result() -> pd.DataFrame:
    return pd.DataFrame(columns=_OUTPUT_COLUMNS)


class YFinanceFxRateSource:
    name = "yfinance"

    def __init__(
        self,
        *,
        max_retries: int = 3,
        backoff_base_seconds: float = 1.0,
        max_workers: int = _MAX_WORKERS,
    ):
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds
        self.max_workers = max_workers
        # See the Protocol in base.py for these three.
        self.unreachable: set[tuple[str, str]] = set()
        self.errored: set[tuple[str, str]] = set()
        self.wait_budget_seconds = 0.0

    def fetch(self, pairs: list[tuple[str, str]], start_date: date, end_date: date) -> pd.DataFrame:
        if not pairs:
            raise ValueError("No currency pairs provided.")
        if start_date > end_date:
            raise ValueError("start_date must be before end_date.")

        outcome = fetch_each(
            pairs,
            lambda pair: self._fetch_one(*pair, start_date, end_date),
            describe=lambda pair: _ticker_for(*pair),
            max_retries=self.max_retries,
            backoff_base_seconds=self.backoff_base_seconds,
            max_workers=self.max_workers,
            wait_budget_seconds=self.wait_budget_seconds,
        )
        self.unreachable = outcome.unreachable
        self.errored = outcome.errored
        self.wait_budget_seconds -= outcome.waited_seconds

        frames = [f for f in outcome.values.values() if f is not None and not f.empty]
        if not frames:
            return _empty_result()
        return pd.concat(frames, ignore_index=True)

    def _fetch_one(
        self, base: str, quote: str, start_date: date, end_date: date
    ) -> pd.DataFrame | None:
        """One request for one pair, or None if it has no rows. Raises whatever yfinance does;
        fetch_each decides what to retry."""
        data = yf.Ticker(_ticker_for(base, quote)).history(
            start=start_date.isoformat(), end=end_date.isoformat()
        )
        return None if data.empty else _reshape_one(base, quote, data)
