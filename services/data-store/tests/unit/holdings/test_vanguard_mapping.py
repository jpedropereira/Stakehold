"""Vanguard holdings lines -> etf_holdings' columns. The lines are synthetic, in the API's shape;
the country map's cases are the ones verified against yfinance prices (see vanguard_mapping)."""

import logging
from pathlib import Path

import pandas as pd
import pytest
from data_store.config_loader import load_ticker_resolution
from data_store.holdings.column_mapping import COLUMN_MAPPING
from data_store.holdings.vanguard_mapping import MARKETS, normalize_vanguard_holdings
from data_store.ticker_resolution import resolve_yfinance_ticker

SUFFIXES = Path(__file__).resolve().parents[3] / "config/yfinance_exchange_suffixes.yaml"


def line(
    ticker="AAPL",
    *,
    country="US",
    security_type="EQ.STOCK",
    name="Apple Inc",
    sector="Information Technology",
    weight=1.0,
):
    return {
        "issuerName": name,
        "securityLongDescription": name,
        "gicsSectorDescription": sector,
        "marketValuePercentage": weight,
        "marketValueBaseCurrency": 4597962276.0,
        "quantity": 12988594.0,
        "ticker": ticker,
        "securityType": security_type,
        "bloombergIsoCountry": country,
        "effectiveDate": "2026-11-30",
    }


def one(item):
    df = normalize_vanguard_holdings("vwce", [item])
    assert len(df) == 1
    return df.iloc[0]


def test_an_equity_line_maps_to_every_stored_column():
    df = normalize_vanguard_holdings("vwce", [line(weight=5.04465)])

    assert list(df.columns) == list(COLUMN_MAPPING)
    row = df.iloc[0]
    assert row["holding_ticker"] == "AAPL"
    assert row["holding_name"] == "Apple Inc"
    assert row["sector"] == "Information Technology"
    assert row["asset_class"] == "Equity"
    assert row["weight_percent"] == pytest.approx(5.04465)
    assert row["market_value"] == pytest.approx(4597962276.0)
    assert row["shares"] == pytest.approx(12988594.0)
    assert row["location"] == "United States"
    assert row["exchange"] == "US Composite"
    assert row["currency"] == "USD"
    # Vanguard gives neither, so they are NULL rather than derived.
    assert pd.isna(row["notional_value"]) and pd.isna(row["price"])


def test_sectors_use_the_labels_ishares_uses():
    # Look-through buckets by label, so one sector must not split between two spellings.
    assert one(line(sector="Communication Services"))["sector"] == "Communication"
    assert one(line(sector="Health Care"))["sector"] == "Health Care"
    assert pd.isna(one(line(sector=None))["sector"])


def test_one_raw_ticker_in_two_markets_keeps_two_listings():
    df = normalize_vanguard_holdings(
        "vwce", [line("1519", country="JP"), line("1519", country="TW")]
    )

    assert df["exchange"].tolist() == ["Tokyo Stock Exchange", "Taiwan Stock Exchange"]
    assert df["currency"].tolist() == ["JPY", "TWD"]


@pytest.mark.parametrize(
    "ticker, exchange",
    [
        ("600519", "Shanghai Stock Exchange"),
        ("688981", "Shanghai Stock Exchange"),
        ("000333", "Shenzhen Stock Exchange"),
        ("300750", "Shenzhen Stock Exchange"),
        ("900905", None),  # a B share: neither rule applies, so no guess
    ],
)
def test_a_china_a_share_listing_follows_its_code(ticker, exchange):
    row = one(line(ticker, country="CN"))

    assert (None if pd.isna(row["exchange"]) else row["exchange"]) == exchange
    assert row["currency"] == "CNY"
    assert row["location"] == "China"


def test_a_market_whose_symbols_yfinance_does_not_use_keeps_its_country_but_no_exchange():
    # Vanguard's Indian symbols are Bloomberg mnemonics (HDFCB), not NSE symbols (HDFCBANK).
    row = one(line("HDFCB", country="IN", name="HDFC Bank Ltd"))

    assert row["location"] == "India"
    assert row["currency"] == "INR"
    assert pd.isna(row["exchange"])


@pytest.mark.parametrize(
    "security_type, ticker, country, asset_class, currency",
    [
        ("CRNY", "USD", "US", "Cash", "USD"),
        ("CRNY", "KRW", "KR", "Cash", "KRW"),
        ("CT.FOREX", "GBP", None, "FX", "GBP"),
        ("CT.SPOT", "JPY", None, "FX", "JPY"),
        ("DE.IND", "ESZ6", "US", "Futures", "USD"),
        ("CT.PORTSWAP", None, "CN", "Swaps", "CNY"),
    ],
)
def test_cash_and_derivative_lines_are_kept_but_never_priced(
    security_type, ticker, country, asset_class, currency
):
    row = one(line(ticker, country=country, security_type=security_type, sector=None))

    assert row["asset_class"] == asset_class
    assert row["sector"] == "Cash and/or Derivatives"
    assert row["currency"] == currency
    assert pd.isna(row["exchange"])


@pytest.mark.parametrize(
    "security_type, asset_class",
    [
        ("EQ.REIT", "Equity"),
        ("EQ.PREF", "Equity"),
        ("EQ.DRCPT", "Equity"),
        ("EQ.FSH", "Equity"),
        ("EQ.RIGHT", "Rights"),
        ("EQ.WRT", "Warrants"),
    ],
)
def test_equity_like_lines_are_equity_only_when_they_trade_as_the_share(security_type, asset_class):
    row = one(line("X", security_type=security_type))

    assert row["asset_class"] == asset_class
    assert (row["exchange"] == "US Composite") == (asset_class == "Equity")


def test_an_unknown_security_type_is_kept_unclassified_and_warned_about(caplog):
    caplog.set_level(logging.WARNING)

    row = one(line("X", security_type="ZZ.NEW", weight=0.5))

    assert pd.isna(row["asset_class"]) and pd.isna(row["exchange"])
    assert row["weight_percent"] == pytest.approx(0.5)
    assert "vwce" in caplog.text and "ZZ.NEW" in caplog.text


def test_an_unknown_country_is_kept_without_location_and_warned_about(caplog):
    caplog.set_level(logging.WARNING)

    row = one(line("X", country="ZZ"))

    assert pd.isna(row["location"]) and pd.isna(row["exchange"]) and pd.isna(row["currency"])
    assert "ZZ" in caplog.text


def test_a_line_without_a_ticker_keeps_a_missing_ticker():
    row = one(line(None, name="L'Oreal SA", country="FR"))

    assert pd.isna(row["holding_ticker"])
    assert row["holding_name"] == "L'Oreal SA"


def test_the_summary_counts_equity_lines_with_and_without_a_listing(caplog):
    caplog.set_level(logging.INFO)

    normalize_vanguard_holdings(
        "vwce",
        [
            line("AAPL"),
            line("7203", country="JP"),
            line("HDFCB", country="IN"),
            line("USD", security_type="CRNY"),
        ],
    )

    assert (
        "vanguard: vwce: 4 line(s), 3 equity line(s): 2 with a listing exchange, "
        "1 without (IN: 1)." in caplog.text
    )


def test_every_derived_exchange_is_in_the_committed_suffix_config():
    suffixes = load_ticker_resolution(SUFFIXES).exchange_suffixes
    derived = {m.exchange for m in MARKETS.values() if m.exchange}
    derived |= {"Shanghai Stock Exchange", "Shenzhen Stock Exchange"}

    assert sorted(derived - suffixes.keys()) == []


@pytest.mark.parametrize(
    "ticker, country, expected",
    [
        ("BRK/B", "US", "BRK-B"),
        ("7203", "JP", "7203.T"),
        ("RR/", "GB", "RR.L"),
        ("700", "HK", "0700.HK"),
        ("2330", "TW", "2330.TW"),
        ("005930", "KR", "005930.KS"),
        ("TECK/B", "CA", "TECK-B.TO"),
        ("DELTA/F", "TH", "DELTA.BK"),
        ("600519", "CN", "600519.SS"),
        ("NOVN", "CH", "NOVN.SW"),
        ("HDFCB", "IN", None),
        ("INVEB", "SE", None),
    ],
)
def test_mapped_lines_resolve_with_ingests_own_rules(ticker, country, expected):
    resolution = load_ticker_resolution(SUFFIXES)
    row = one(line(ticker, country=country))
    exchange = None if pd.isna(row["exchange"]) else row["exchange"]

    assert (
        resolve_yfinance_ticker(
            ticker, exchange, resolution.exchange_suffixes, resolution.ticker_overrides
        )
        == expected
    )


def test_a_cash_line_in_an_unmapped_country_keeps_its_currency_without_a_warning(caplog):
    # VWCE holds euro cash under Bloomberg's "XE" (the eurozone) and zero-weight balances in
    # currencies of markets it doesn't map (PKR, RUB). The currency is the line's own ticker,
    # and a cash line needs no listing, so there is nothing to warn about.
    caplog.set_level(logging.WARNING)

    row = one(line("EUR", country="XE", security_type="CRNY", name="Euro", sector=None))

    assert row["currency"] == "EUR"
    assert pd.isna(row["location"])
    assert caplog.text == ""
