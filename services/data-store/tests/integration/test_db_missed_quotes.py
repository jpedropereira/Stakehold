"""A ticker the provider didn't answer for in one daily ingest, and the next run filling it in."""

import os
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import psycopg
import pytest
from data_store import pipeline
from data_store.config_loader import TickerConfig
from shared.db.connection import apply_schema

pytestmark = pytest.mark.integration

SCHEMA_PATH = Path(__file__).parents[2] / "src" / "data_store" / "db" / "schema.sql"


@pytest.fixture
def conn():
    connection = psycopg.connect(os.environ["DATABASE_URL"])
    apply_schema(connection, SCHEMA_PATH)

    def wipe():
        with connection.cursor() as cur:
            cur.execute("DELETE FROM raw_market_data WHERE ticker IN ('ANSWERED', 'MISSED')")
        connection.commit()

    wipe()
    yield connection
    wipe()
    connection.close()


class SometimesSilentSource:
    """Prices for every day asked for, except for tickers in `silent`, which get no answer."""

    name = "yfinance"

    def __init__(self):
        self.silent = set()
        self.unreachable = set()
        self.errored = set()
        self.wait_budget_seconds = 0.0

    def fetch(self, tickers, start_date, end_date):
        self.unreachable = self.silent & set(tickers)
        days = pd.date_range(
            max(start_date, date(2024, 1, 1)), end_date, freq="D", inclusive="left"
        ).date
        rows = [
            [ticker, day, *[100.0 + day.day] * 5, 1000, 0.0, 0.0]
            for ticker in tickers
            if ticker not in self.silent
            for day in days
        ]
        columns = "ticker price_date open high low close adj_close volume dividends stock_splits"
        return pd.DataFrame(rows, columns=columns.split())


def _ingest(conn, end):
    tracked = [TickerConfig(t, t, "equity", "yfinance", True) for t in ("ANSWERED", "MISSED")]
    return pipeline.ingest_market_data(
        conn,
        [],
        tracked,
        {},
        end - timedelta(days=3),
        end,
        catch_up_limit=end - timedelta(days=366),
    )


def _days(conn, ticker):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT price_date FROM raw_market_data WHERE ticker = %s ORDER BY price_date",
            (ticker,),
        )
        return [row[0].day for row in cur.fetchall()]


def test_the_next_run_fills_in_what_a_missed_ticker_lacks(conn, monkeypatch):
    source = SometimesSilentSource()
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: source)
    _ingest(conn, date(2024, 1, 6))

    # Missed for longer than the 3-day window, so only the catch-up can fill the gap.
    source.silent = {"MISSED"}
    missed = _ingest(conn, date(2024, 1, 15))
    assert (missed["status"], missed["tickers_unreachable"]) == ("partial", 1)
    assert _days(conn, "MISSED") == list(range(1, 6))
    assert _days(conn, "ANSWERED") == list(range(1, 15))

    source.silent = set()
    recovered = _ingest(conn, date(2024, 1, 16))
    again = _ingest(conn, date(2024, 1, 16))

    assert recovered["status"] == again["status"] == "ok"
    assert _days(conn, "MISSED") == _days(conn, "ANSWERED") == list(range(1, 16))
