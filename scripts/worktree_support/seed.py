"""Load synthetic market history through the normal data-store repositories."""

import os
from datetime import date, timedelta

import pandas as pd
from data_store.config_loader import TickerConfig
from data_store.market_data.repository import save_raw_market_data
from data_store.pipeline import calculate_returns
from data_store.tracked_tickers.repository import (
    mark_ready,
    save_config_tickers,
    set_listing_details,
)
from shared.db.connection import get_connection


def main():
    ticker = "WTDEMO"
    source = "yfinance"
    start = date(2024, 1, 1)
    rows = []
    for day in range(365):
        price = 100 + day / 10
        rows.append(
            {
                "ticker": ticker,
                "price_date": start + timedelta(days=day),
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "adj_close": price,
                "volume": 1000,
                "dividends": 1 if day == 90 else 0,
                "stock_splits": 0,
            }
        )
    with get_connection(os.environ["DATABASE_URL"]) as conn:
        save_config_tickers(
            conn,
            inserts=[TickerConfig(ticker, "Worktree Demo", "stock", source, True)],
            updates=[],
        )
        set_listing_details(conn, ticker, source, currency="USD", exchange="NYSE")
        save_raw_market_data(conn, source, "stock", pd.DataFrame(rows))
        result = calculate_returns(conn, only_tickers={ticker})
        if not result["rows_saved"]:
            raise RuntimeError("No market returns were calculated for the worktree fixture")
        mark_ready(conn, ticker, source)


if __name__ == "__main__":
    main()
