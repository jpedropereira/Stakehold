"""A split restates the provider's whole history; ours has to follow.

The daily ingest only re-fetches a rolling window. When a ticker splits, the provider rewrites
every historical price and dividend into the new scale, so any stored row outside that window
keeps the old one -- leaving a single ticker's series on two scales at once, with a step change
at the window boundary that is indistinguishable from a real several-hundred-percent move.

These tests use a fake source rather than the network, so what they prove is the refresh logic
and what actually lands in Postgres, not provider connectivity.
"""

import os
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd
import psycopg
import pytest
from data_store import pipeline
from data_store.config_loader import TickerConfig
from shared.db.connection import apply_schema

pytestmark = pytest.mark.integration

SCHEMA_PATH = Path(__file__).parents[2] / "src" / "data_store" / "db" / "schema.sql"


def _connect():
    conn = psycopg.connect(os.environ["DATABASE_URL"])
    apply_schema(conn, SCHEMA_PATH)
    return conn


@pytest.fixture(autouse=True)
def clean_table():
    def wipe():
        conn = _connect()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM market_returns WHERE ticker IN ('TEST', 'HEALTHY')")
            cur.execute("DELETE FROM raw_market_data WHERE ticker IN ('TEST', 'HEALTHY')")
        conn.commit()
        conn.close()

    wipe()
    yield
    wipe()


class SplittingMarketDataSource:
    """Mimics what the provider actually does around a split.

    The important behaviour, and the reason this bug exists: once a split has happened the
    provider restates *every* date it is asked for into the new scale -- not just the dates
    after the split. Verified against stored data: AAPL's 2020-08-28 close reads 124.8075
    against the 499.23 it actually traded at that day.
    """

    name = "yfinance"
    errored = frozenset()
    unreachable = frozenset()  # never fails to reach the provider

    def __init__(self, *, base_close=100.0):
        self.base_close = base_close
        self.split_date = None
        self.ratio = 1.0
        self.fetch_calls = []

    def apply_split(self, split_date, ratio):
        self.split_date = split_date
        self.ratio = ratio

    def fetch(self, tickers, start_date, end_date):
        self.fetch_calls.append((tickers[0], start_date, end_date))
        dates = pd.date_range(start_date, end_date, freq="D").date
        close = self.base_close / self.ratio
        return pd.DataFrame(
            {
                "ticker": tickers[0],
                "price_date": dates,
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "adj_close": close,
                "volume": 1000,
                "dividends": 0.0,
                "stock_splits": [self.ratio if d == self.split_date else 0.0 for d in dates],
            }
        )


def _tracked():
    return [
        TickerConfig(
            ticker="TEST",
            display_name="Test",
            asset_type="equity",
            price_source="yfinance",
            enabled=True,
        )
    ]


def _stored_closes(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT DISTINCT close FROM raw_market_data WHERE ticker = 'TEST'")
        return {row[0] for row in cur.fetchall()}


def _row_count(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM raw_market_data WHERE ticker = 'TEST'")
        return cur.fetchone()[0]


def test_a_split_restates_history_the_daily_window_does_not_cover(monkeypatch):
    conn = _connect()
    source = SplittingMarketDataSource()
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: source)
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    # History on the pre-split scale, well outside any daily ingest window.
    pipeline.backfill_market_data(
        conn, [], _tracked(), {}, date(2024, 1, 1), date(2024, 1, 10), delay_seconds=0
    )
    assert _stored_closes(conn) == {Decimal("100.0000")}

    # The ticker splits 4-for-1. The provider now reports every date at a quarter of what it
    # used to; the daily ingest sees only a three-day window that happens to contain the split.
    source.apply_split(date(2024, 1, 12), 4.0)
    result = pipeline.ingest_market_data(
        conn, [], _tracked(), {}, date(2024, 1, 11), date(2024, 1, 13)
    )

    # The whole series is on one scale. Without the refresh the 1-10 January rows would still
    # read 100 while the new ones read 25 -- a 4x cliff at the window boundary.
    assert _stored_closes(conn) == {Decimal("25.0000")}
    assert result["splits_refreshed"] == 1
    assert result["splits_refresh_failed"] == 0
    conn.close()


def test_the_refresh_rewrites_rows_rather_than_duplicating_them(monkeypatch):
    conn = _connect()
    source = SplittingMarketDataSource()
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: source)
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.backfill_market_data(
        conn, [], _tracked(), {}, date(2024, 1, 1), date(2024, 1, 10), delay_seconds=0
    )
    source.apply_split(date(2024, 1, 12), 4.0)
    pipeline.ingest_market_data(conn, [], _tracked(), {}, date(2024, 1, 11), date(2024, 1, 13))

    # 1-13 January inclusive, once each: the refresh goes through the same upsert as everything
    # else, so re-fetching an already-stored date updates it in place.
    assert _row_count(conn) == 13
    conn.close()


def test_an_ordinary_day_does_not_trigger_a_refresh(monkeypatch):
    conn = _connect()
    source = SplittingMarketDataSource()
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: source)
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.backfill_market_data(
        conn, [], _tracked(), {}, date(2024, 1, 1), date(2024, 1, 10), delay_seconds=0
    )
    before = len(source.fetch_calls)

    result = pipeline.ingest_market_data(
        conn, [], _tracked(), {}, date(2024, 1, 11), date(2024, 1, 13)
    )

    # The common path stays one fetch: a whole-history request on every ordinary day would be
    # a large, pointless load on a rate-limited provider.
    assert len(source.fetch_calls) == before + 1
    assert result["splits_refreshed"] == 0
    conn.close()


def test_force_refresh_repairs_a_history_left_on_two_scales(monkeypatch):
    """The recovery path for a history that is already on two scales in the database.

    The daily ingest no longer stores one, and with the split row already stored it won't restate
    the history either, so this is the only way back to a consistent series -- plain backfill would
    skip the ticker outright for already having rows.
    """
    conn = _connect()
    source = SplittingMarketDataSource()
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: source)
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.backfill_market_data(
        conn, [], _tracked(), {}, date(2024, 1, 1), date(2024, 1, 10), delay_seconds=0
    )
    # Corrupt the series the way a missed split would: newer rows on the post-split scale,
    # older ones left behind on the pre-split scale.
    source.apply_split(date(2024, 1, 12), 4.0)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO raw_market_data "
            "(ticker, price_date, source, asset_type, close, stock_splits) "
            "VALUES ('TEST', '2024-01-12', 'yfinance', 'equity', 25.0, 4.0)"
        )
    conn.commit()
    assert _stored_closes(conn) == {Decimal("100.0000"), Decimal("25.0000")}

    # A plain backfill cannot fix this -- the ticker already has rows, so it is skipped.
    pipeline.backfill_market_data(
        conn, [], _tracked(), {}, None, date(2024, 1, 13), delay_seconds=0
    )
    assert _stored_closes(conn) == {Decimal("100.0000"), Decimal("25.0000")}

    pipeline.backfill_market_data(
        conn,
        [],
        _tracked(),
        {},
        date(2024, 1, 1),
        date(2024, 1, 13),
        delay_seconds=0,
        force_refresh=True,
    )

    assert _stored_closes(conn) == {Decimal("25.0000")}
    conn.close()


# --- a refresh that fails, and the returns rebuild after it --------------------------------------


class TwoTickerSource:
    """TEST splits 4-for-1 on `SPLIT_DAY`; HEALTHY never does. Both rise by 1 a day, before
    scaling. `refresh_fails` fails TEST's full-history fetch only."""

    name = "yfinance"
    errored = frozenset()
    unreachable = frozenset()
    SPLIT_DAY = date(2024, 1, 12)

    def __init__(self):
        self.has_split = False
        self.refresh_fails = False
        self.omit_dates = set()
        self.unstorable_dates = set()

    def fetch(self, tickers, start_date, end_date):
        if self.refresh_fails and start_date == date(2024, 1, 1):
            return pd.DataFrame(columns=["ticker", "price_date", "stock_splits"])
        rows = []
        for ticker in tickers:
            splits = self.has_split and ticker == "TEST"
            for day in pd.date_range(start_date, end_date, freq="D", inclusive="left").date:
                if day in self.omit_dates:
                    continue
                close = (100.0 + (day - date(2024, 1, 1)).days) / (4.0 if splits else 1.0)
                ratio = 4.0 if splits and day == self.SPLIT_DAY else 0.0
                adj_close = 1e15 if day in self.unstorable_dates else close
                rows.append([ticker, day] + [close] * 4 + [adj_close, 1000, 0.0, ratio])
        return pd.DataFrame(
            rows,
            columns=[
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
            ],
        )


def _two_tracked():
    return [
        TickerConfig(
            ticker=ticker,
            display_name=ticker,
            asset_type="equity",
            price_source="yfinance",
            enabled=True,
        )
        for ticker in ("TEST", "HEALTHY")
    ]


def _ingest(conn, end, *, days=3):
    return pipeline.ingest_market_data(
        conn,
        [],
        _two_tracked(),
        {},
        end - timedelta(days=days),
        end,
        catch_up_limit=end - timedelta(days=366),
    )


def _published(conn, ticker):
    """What the price API serves for a ticker, without the calculation timestamp."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT price_date, split_adjusted_close, future_split_factor, price_return, "
            "dividend_return, simple_return, log_return "
            "FROM market_returns WHERE ticker = %s ORDER BY price_date",
            (ticker,),
        )
        return cur.fetchall()


@pytest.fixture
def split_pending(monkeypatch):
    """Both tickers stored and published to 01-10, then TEST splits and its refresh fails."""
    conn = _connect()
    source = TwoTickerSource()
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: source)
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)
    pipeline.backfill_market_data(
        conn, [], _two_tracked(), {}, date(2024, 1, 1), date(2024, 1, 11), delay_seconds=0
    )
    pipeline.calculate_returns(conn)
    source.has_split = True
    source.refresh_fails = True
    yield conn, source
    conn.close()


def test_a_failed_refresh_advances_only_the_healthy_series(split_pending):
    conn, _ = split_pending
    last_good = _published(conn, "TEST")

    result = _ingest(conn, date(2024, 1, 14))
    pipeline.calculate_returns(conn)

    assert result["status"] == "partial"
    assert result["splits_refresh_failed"] == 1
    assert _published(conn, "HEALTHY")[-1][0] == date(2024, 1, 13)
    assert _published(conn, "TEST") == last_good


def test_a_later_successful_refresh_recovers_the_series_idempotently(split_pending):
    conn, source = split_pending
    _ingest(conn, date(2024, 1, 14))
    pipeline.calculate_returns(conn)

    source.refresh_fails = False
    result = _ingest(conn, date(2024, 1, 15))
    pipeline.calculate_returns(conn)
    recovered = _published(conn, "TEST")

    assert result["status"] == "ok"
    assert result["splits_refreshed"] == 1
    assert [row[0] for row in recovered] == [date(2024, 1, d) for d in range(1, 15)]
    # Every close is on the new scale, so no day moves by anything like the 4x split.
    assert recovered[0][1] == Decimal("25")
    assert all(abs(row[3]) < Decimal("0.02") for row in recovered[1:])

    again = _ingest(conn, date(2024, 1, 15))
    pipeline.calculate_returns(conn)

    assert again["status"] == "ok"
    assert again["splits_refreshed"] == 0
    assert _published(conn, "TEST") == recovered


def test_a_refresh_still_recovers_after_the_split_day_left_the_rolling_window(split_pending):
    conn, source = split_pending
    _ingest(conn, date(2024, 1, 14))

    source.refresh_fails = False
    result = _ingest(conn, date(2024, 2, 1))
    pipeline.calculate_returns(conn)

    published = _published(conn, "TEST")
    assert result["splits_refreshed"] == 1
    assert published[-1][0] == date(2024, 1, 31)
    assert all(abs(row[3]) < Decimal("0.02") for row in published[1:])


@pytest.mark.parametrize("problem", ["omit_dates", "unstorable_dates"])
def test_a_refresh_that_cannot_replace_a_stored_row_leaves_the_last_good_series(
    split_pending, problem
):
    conn, source = split_pending
    last_good = _published(conn, "TEST")
    source.refresh_fails = False
    setattr(source, problem, {date(2024, 1, 5)})

    result = _ingest(conn, date(2024, 1, 14))
    pipeline.calculate_returns(conn)

    assert result["status"] == "partial"
    assert _published(conn, "TEST") == last_good
