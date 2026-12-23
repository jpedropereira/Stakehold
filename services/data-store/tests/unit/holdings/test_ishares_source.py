"""The iShares holdings source: page -> CSV URL -> parsed CSV -> stored columns, plus the CSV's
own report date. The scraper and the HTTP fetch are faked; their own tests cover them."""

import logging
from datetime import date

import pandas as pd
from data_store.config_loader import FundConfig
from data_store.holdings import ishares_source
from data_store.holdings.column_mapping import COLUMN_MAPPING
from data_store.holdings.parser import parse_holdings_csv

FUND = FundConfig(
    key="iwda",
    display_name="iShares Core MSCI World",
    provider="ishares",
    url="https://example.com/iwda",
    isin=None,
    price_source="yfinance",
    enabled=True,
)

CSV = (
    'Fund Holdings as of,"{report_date}"\n\n'
    "Ticker,Name,Sector,Asset Class,Market Value,Weight (%),Notional Value,"
    "Shares,Price,Location,Exchange,Market Currency\n"
    "AAPL,APPLE,Information Technology,Equity,10,60,10,1,10,United States,NASDAQ,USD\n"
    "-,USD CASH,Cash and/or Derivatives,Cash,1,40,1,1,1,United States,-,USD\n"
)


def _patch(monkeypatch, report_date):
    requested = []

    def resolve(url):
        requested.append(url)
        return "https://example.com/iwda.csv"

    monkeypatch.setattr(ishares_source, "get_holdings_csv_url", resolve)
    monkeypatch.setattr(
        ishares_source,
        "fetch_holdings_csv",
        lambda url: parse_holdings_csv(CSV.format(report_date=report_date)),
    )
    return requested


def test_fetch_returns_the_stored_columns_and_the_csvs_report_date(monkeypatch):
    requested = _patch(monkeypatch, "13/Aug/2026")

    snapshot = ishares_source.ISharesHoldingsSource().fetch(FUND)

    assert requested == [FUND.url]
    assert list(snapshot.holdings.columns) == list(COLUMN_MAPPING)
    assert snapshot.holdings["holding_ticker"].tolist()[0] == "AAPL"
    assert snapshot.report_date == date(2026, 8, 13)


def test_an_unreadable_report_date_is_none_and_warned_about(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    _patch(monkeypatch, "sometime in August")

    snapshot = ishares_source.ISharesHoldingsSource().fetch(FUND)

    assert snapshot.report_date is None
    assert "iwda" in caplog.text and "sometime in August" in caplog.text
    assert isinstance(snapshot.holdings, pd.DataFrame)


def test_it_has_no_cheap_report_date_check():
    # Finding the report date means driving a browser through the fund page, which is the
    # whole cost of a fetch, so the source never claims one and the fund is always fetched.
    assert ishares_source.ISharesHoldingsSource().latest_report_date(FUND) is None
