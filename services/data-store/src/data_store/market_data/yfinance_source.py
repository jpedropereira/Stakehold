import logging
from collections import Counter
from datetime import date

import pandas as pd
import yfinance as yf
from data_store.currency_units import minor_unit_divisor
from data_store.yfinance_retry import fetch_each

logger = logging.getLogger(__name__)

# yfinance defaults to swallowing exceptions -- returning an empty frame and logging internally
# via its own logger -- rather than raising them (confirmed against the installed yfinance
# 1.6.0's scrapers/history.py, which gates every non-YFRateLimitError exception behind
# `YfConfig.debug.hide_exceptions`, default True). Left alone, a transient network failure and
# "this ticker genuinely has no data" would be indistinguishable from the return value, and the
# retries (fetch_each) would never fire. This is yfinance's own documented replacement for the
# deprecated `raise_errors` parameter, and mirrors what yf.download() does internally for its
# own per-ticker fetches (temporarily flips the equivalent flag for the duration of a download).
yf.config.debug.hide_exceptions = False

_OUTPUT_COLUMNS = [
    "ticker",
    "price_date",
    "open",
    "high",
    "low",
    "close",
    "adj_close",
    "volume",
    "dividends",
    "stock_splits",
]

_COLUMN_RENAMES = {
    "Date": "price_date",
    "Open": "open",
    "High": "high",
    "Low": "low",
    "Close": "close",
    "Adj Close": "adj_close",
    "Volume": "volume",
    "Dividends": "dividends",
    "Stock Splits": "stock_splits",
}

# Caps concurrent Ticker.history() calls per fetch() invocation. There is no bulk endpoint being
# protected here -- Ticker.history() is always one HTTP request per ticker, and so was
# yf.download() under the hood (confirmed: it fans out to one _download_one call per ticker,
# threaded) -- so this is purely a concurrency cap, mirroring the spirit of yf.download()'s own
# `min(len(tickers), cpu_count()*2)` heuristic without being unbounded.
_MAX_WORKERS = 10

# The columns that are an amount of money, so they are in the quote currency's unit. Volume (a
# share count) and stock splits (a ratio) are not.
_MONEY_COLUMNS = ["open", "high", "low", "close", "adj_close", "dividends"]


def _reshape_one(ticker: str, data: pd.DataFrame, currency: str | None) -> pd.DataFrame:
    reshaped = data.reset_index().rename(columns=_COLUMN_RENAMES)
    reshaped["ticker"] = ticker
    reshaped["price_date"] = pd.to_datetime(reshaped["price_date"]).dt.date
    # A day with no close isn't a finished observation. When a request ends before the current
    # session, Yahoo appends the in-progress session's bar without a close, stamped with the last
    # day requested (seen 2026-10-13: ASML.AS's live 10-13 bar came back as 10-12). Storing it
    # would leave a mis-dated row the daily ingest's catch-up never re-fetches, and
    # returns/calculator.py can't anchor the next day's return to it. Left out, the date stays
    # missing and a later run fetches it. A day missing only volume (or with a zero
    # dividend/split, which yfinance always fills rather than omitting) is still real and kept.
    reshaped = reshaped.dropna(subset=["close"])
    # Stored prices are always in the major unit, so a price in pence and an FX rate for GBP can
    # be combined directly (IQ-1). yfinance quotes LSE, JSE and TASE listings in minor units
    # (GBp, ZAc, ILA), and doesn't rescale them itself unless `repair=True`, and even then only
    # internally: it reverts to the quote unit before returning. Dividends move with prices, so
    # each dividend keeps the same ratio to its close it had as fetched.
    divisor = minor_unit_divisor(currency)
    if divisor != 1:
        reshaped[_MONEY_COLUMNS] = reshaped[_MONEY_COLUMNS] / divisor
    return reshaped[_OUTPUT_COLUMNS]


def _empty_result() -> pd.DataFrame:
    return pd.DataFrame(columns=_OUTPUT_COLUMNS)


class YFinanceMarketDataSource:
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
        self.unreachable: set[str] = set()
        self.errored: set[str] = set()
        self.wait_budget_seconds = 0.0

    def fetch(self, tickers: list[str], start_date: date, end_date: date) -> pd.DataFrame:
        if not tickers:
            raise ValueError("No tickers provided.")
        if start_date > end_date:
            raise ValueError("start_date must be before end_date.")

        outcome = fetch_each(
            tickers,
            lambda ticker: self._fetch_one(ticker, start_date, end_date),
            describe=str,
            max_retries=self.max_retries,
            backoff_base_seconds=self.backoff_base_seconds,
            max_workers=self.max_workers,
            wait_budget_seconds=self.wait_budget_seconds,
        )
        self.unreachable = outcome.unreachable
        self.errored = outcome.errored
        self.wait_budget_seconds -= outcome.waited_seconds

        frames = []
        minor_units: Counter[str] = Counter()
        for result in outcome.values.values():
            if result is None or result[0].empty:
                continue
            frame, currency = result
            frames.append(frame)
            if minor_unit_divisor(currency) != 1:
                minor_units[currency] += 1

        if minor_units:
            logger.info(
                "yfinance: rescaled %d of %d ticker(s) quoted in minor units to the major unit "
                "(%s).",
                sum(minor_units.values()),
                len(tickers),
                ", ".join(f"{unit}: {n}" for unit, n in sorted(minor_units.items())),
            )

        if not frames:
            return _empty_result()
        return pd.concat(frames, ignore_index=True)

    def _fetch_one(
        self, ticker: str, start_date: date, end_date: date
    ) -> tuple[pd.DataFrame, str | None] | None:
        """One request for one ticker: the reshaped frame with the quote currency yfinance
        reported for it, or None if it has no rows. Raises whatever yfinance does; fetch_each
        decides what to retry."""
        yf_ticker = yf.Ticker(ticker)
        data = yf_ticker.history(
            start=start_date.isoformat(),
            end=end_date.isoformat(),
            auto_adjust=False,
            actions=True,
        )
        if data.empty:
            return None
        currency = _quote_currency(yf_ticker)
        return _reshape_one(ticker, data, currency), currency


def _quote_currency(yf_ticker) -> str | None:
    """The currency yfinance reports the history it just returned in: `history()` fills in
    `history_metadata` from the same response, so reading it costs no extra request. None, with
    a warning, when it isn't there. The prices are then stored as fetched, which is wrong by
    100x if the listing quotes in a minor unit."""
    try:
        currency = yf_ticker.history_metadata.get("currency")
    except Exception:
        logger.warning(
            "yfinance: couldn't read the quote currency for %s", yf_ticker.ticker, exc_info=True
        )
        return None
    if not currency:
        logger.warning(
            "yfinance: %s came back with no currency, so its prices are stored as fetched, "
            "unrescaled.",
            yf_ticker.ticker,
        )
        return None
    return currency
