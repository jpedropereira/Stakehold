import logging
import pickle
from datetime import date

import pandas as pd
import pytest
from data_store import pipeline
from data_store.config_loader import FundConfig, TickerConfig
from data_store.holdings.base import HoldingsSnapshot
from data_store.holdings.column_mapping import COLUMN_MAPPING


def make_fund(*, provider="ishares", price_source="yfinance", key="test_fund"):
    return FundConfig(
        key=key,
        display_name="Test Fund",
        provider=provider,
        url="https://example.com/fund",
        isin=None,
        price_source=price_source,
        enabled=True,
    )


def make_tracked_ticker(*, ticker, asset_type, price_source="yfinance"):
    return TickerConfig(
        ticker=ticker,
        display_name=ticker,
        asset_type=asset_type,
        price_source=price_source,
        enabled=True,
    )


class FakeMarketDataSource:
    name = "yfinance"
    errored = frozenset()
    unreachable = frozenset()  # never fails to reach the provider

    def __init__(self):
        self.fetch_calls = []

    def fetch(self, tickers, start_date, end_date):
        self.fetch_calls.append((sorted(tickers), start_date, end_date))
        return pd.DataFrame({"ticker": tickers, "price_date": [start_date] * len(tickers)})


class FakeHoldingsSource:
    """A provider whose report-date check and fetch are scripted, and which records calls."""

    def __init__(self, *, latest=None, report_date=date(2026, 11, 30), weights=(60.0, 40.0)):
        self.latest = latest
        self.report_date = report_date
        self.weights = weights
        self.calls = []

    def latest_report_date(self, fund):
        self.calls.append(("latest_report_date", fund.key))
        return self.latest

    def fetch(self, fund):
        self.calls.append(("fetch", fund.key))
        holdings = pd.DataFrame({col: [None] * len(self.weights) for col in COLUMN_MAPPING})
        holdings["holding_ticker"] = [f"T{i}" for i in range(len(self.weights))]
        holdings["weight_percent"] = list(self.weights)
        return HoldingsSnapshot(holdings=holdings, report_date=self.report_date)


def _patch_holdings(monkeypatch, source, *, stored=None):
    """Install `source` as the "ishares" provider; `stored` is the report dates already stored."""
    saved = []
    monkeypatch.setitem(pipeline.HOLDINGS_SOURCES, "ishares", lambda: source)
    monkeypatch.setattr(pipeline, "get_latest_report_dates", lambda conn: dict(stored or {}))

    def fake_save(conn, fund_key, as_of_date, df, report_date=None):
        saved.append((fund_key, as_of_date, df["holding_ticker"].tolist(), report_date))
        return len(df)

    monkeypatch.setattr(pipeline, "save_holdings", fake_save)
    return saved


def test_ingest_holdings_saves_the_providers_snapshot_with_its_report_date(monkeypatch):
    source = FakeHoldingsSource()
    saved = _patch_holdings(monkeypatch, source)

    count = pipeline.ingest_holdings(object(), make_fund(), date(2026, 12, 22))

    assert count == 2
    assert saved == [("test_fund", date(2026, 12, 22), ["T0", "T1"], date(2026, 11, 30))]


@pytest.mark.parametrize("provider", ["ishares", "vanguard"])
def test_each_configurable_provider_has_a_holdings_source(provider):
    source = pipeline.HOLDINGS_SOURCES[provider]()

    assert callable(source.fetch) and callable(source.latest_report_date)


def test_ingest_holdings_raises_on_unknown_provider():
    fund = make_fund(provider="unknown_provider")

    with pytest.raises(ValueError, match="unknown_provider"):
        pipeline.ingest_holdings(object(), fund, date(2026, 1, 1))


def test_ingest_holdings_skips_a_fund_whose_report_is_already_stored(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    source = FakeHoldingsSource(latest=date(2026, 11, 30))
    saved = _patch_holdings(monkeypatch, source, stored={"test_fund": date(2026, 11, 30)})

    result = pipeline.ingest_holdings(object(), make_fund(), date(2026, 12, 22))

    assert result is None
    assert source.calls == [("latest_report_date", "test_fund")]  # the snapshot isn't fetched
    assert saved == []
    assert "test_fund: provider report date 2026-11-30 is already stored" in caplog.text


def test_ingest_holdings_fetches_when_the_provider_has_a_newer_report(monkeypatch):
    source = FakeHoldingsSource(latest=date(2026, 11, 30))
    saved = _patch_holdings(monkeypatch, source, stored={"test_fund": date(2026, 10, 31)})

    assert pipeline.ingest_holdings(object(), make_fund(), date(2026, 12, 22)) == 2
    assert [call[0] for call in source.calls] == ["latest_report_date", "fetch"]
    assert len(saved) == 1


@pytest.mark.parametrize("stored", [{}, {"test_fund": None}, {"other_fund": date(2026, 11, 30)}])
def test_ingest_holdings_fetches_without_checking_when_no_report_date_is_stored(
    monkeypatch, stored
):
    source = FakeHoldingsSource(latest=date(2026, 11, 30))
    _patch_holdings(monkeypatch, source, stored=stored)

    assert pipeline.ingest_holdings(object(), make_fund(), date(2026, 12, 22)) == 2
    assert source.calls == [("fetch", "test_fund")]


def test_ingest_holdings_fetches_when_the_provider_cannot_say_cheaply(monkeypatch):
    source = FakeHoldingsSource(latest=None)
    _patch_holdings(monkeypatch, source, stored={"test_fund": date(2026, 11, 30)})

    assert pipeline.ingest_holdings(object(), make_fund(), date(2026, 12, 22)) == 2
    assert [call[0] for call in source.calls] == ["latest_report_date", "fetch"]


def test_ingest_holdings_rejects_a_snapshot_with_no_usable_weight_before_saving(monkeypatch):
    source = FakeHoldingsSource(weights=(0.0, 0.0))
    saved = _patch_holdings(monkeypatch, source)

    with pytest.raises(ValueError, match="weight"):
        pipeline.ingest_holdings(object(), make_fund(), date(2026, 12, 22))
    assert saved == []


def test_ingest_holdings_logs_the_report_date_beside_the_stored_snapshot_date(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    _patch_holdings(monkeypatch, FakeHoldingsSource(report_date=None))

    pipeline.ingest_holdings(object(), make_fund(), date(2026, 12, 22))

    assert (
        "ingest-holdings: test_fund provider report date unknown, stored snapshot date "
        "2026-12-22." in caplog.text
    )


def _patch_market_data_source(monkeypatch, fake_source, save_calls):
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(
        pipeline,
        "save_raw_market_data",
        lambda conn_arg, source, asset_type, df: save_calls.append(
            (source, asset_type, sorted(df["ticker"]))
        )
        or len(df),
    )


# --- ingest_market_data -----------------------------------------------------------------------


def test_ingest_market_data_prices_holdings_derived_tickers_as_equity(monkeypatch):
    fund = make_fund()
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []
    get_tickers_calls = []

    def fake_get_latest_tickers(conn_arg, fund_key):
        get_tickers_calls.append((conn_arg, fund_key))
        return [("AAPL", "NASDAQ"), ("MSFT", "NASDAQ")]

    monkeypatch.setattr(pipeline, "get_latest_tickers", fake_get_latest_tickers)
    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    result = pipeline.ingest_market_data(
        conn, [fund], [], {"NASDAQ": None}, date(2026, 1, 1), date(2026, 1, 10)
    )

    assert result["rows_saved"] == 2
    assert get_tickers_calls == [(conn, fund.key)]
    assert save_calls == [("yfinance", "equity", ["AAPL", "MSFT"])]


def test_ingest_market_data_suffixes_holdings_derived_ticker_by_exchange(monkeypatch):
    fund = make_fund()
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []

    monkeypatch.setattr(
        pipeline,
        "get_latest_tickers",
        lambda c, k: [("0700", "Hong Kong Exchanges And Clearing Ltd")],
    )
    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    pipeline.ingest_market_data(
        conn,
        [fund],
        [],
        {"Hong Kong Exchanges And Clearing Ltd": ".HK"},
        date(2026, 1, 1),
        date(2026, 1, 10),
    )

    assert save_calls == [("yfinance", "equity", ["0700.HK"])]


def test_ingest_market_data_skips_and_warns_on_unmapped_exchange(monkeypatch, caplog):
    fund = make_fund()
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []

    monkeypatch.setattr(
        pipeline,
        "get_latest_tickers",
        lambda c, k: [("AAPL", "NASDAQ"), ("0005", "NO MARKET (E.G. UNLISTED)")],
    )
    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    with caplog.at_level("WARNING"):
        result = pipeline.ingest_market_data(
            conn, [fund], [], {"NASDAQ": None}, date(2026, 1, 1), date(2026, 1, 10)
        )

    assert result["rows_saved"] == 1
    assert save_calls == [("yfinance", "equity", ["AAPL"])]
    assert "0005" in caplog.text
    assert "NO MARKET (E.G. UNLISTED)" in caplog.text


def test_ingest_market_data_summarises_holdings_with_no_exchange_once_per_fund(monkeypatch, caplog):
    # Vanguard leaves the exchange out where no single listing venue is verified. Those holdings
    # are skipped from pricing, so it's a warning, but one per fund rather than one per holding.
    fund = make_fund()
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []

    monkeypatch.setattr(
        pipeline,
        "get_latest_tickers",
        lambda c, k: [("AAPL", "NASDAQ"), ("HDFCB", None), ("NOVOB", None), ("SCC", "  ")],
    )
    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    with caplog.at_level(logging.INFO):
        pipeline.ingest_market_data(
            conn, [fund], [], {"NASDAQ": None}, date(2026, 1, 1), date(2026, 1, 10)
        )

    assert save_calls == [("yfinance", "equity", ["AAPL"])]
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert warnings == [
        f"ingest-market-data: {fund.key}: 3 holding(s) have no listing exchange, not priced."
    ]


def test_ingest_market_data_prices_an_overridden_holding_with_no_exchange(monkeypatch, caplog):
    fund = make_fund()
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []

    monkeypatch.setattr(pipeline, "get_latest_tickers", lambda c, k: [("CICT", None)])
    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    with caplog.at_level(logging.INFO):
        pipeline.ingest_market_data(
            conn,
            [fund],
            [],
            {},
            date(2026, 1, 1),
            date(2026, 1, 10),
            ticker_overrides={"CICT": "C38U.SI"},
        )

    assert save_calls == [("yfinance", "equity", ["C38U.SI"])]
    assert "no listing exchange" not in caplog.text


def test_ingest_market_data_prices_tracked_tickers_with_their_own_asset_type(monkeypatch):
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []
    tracked = [make_tracked_ticker(ticker="IWDA.AS", asset_type="etf")]

    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    result = pipeline.ingest_market_data(conn, [], tracked, {}, date(2026, 1, 1), date(2026, 1, 10))

    assert result["rows_saved"] == 1
    assert save_calls == [("yfinance", "etf", ["IWDA.AS"])]


def test_ingest_market_data_tracked_ticker_never_suffix_resolved(monkeypatch):
    # tracked_tickers entries are already fully yfinance-ready -- exchange_suffixes having no
    # (or any) entry for them must never matter, since they never go through resolution at all.
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []
    tracked = [make_tracked_ticker(ticker="IWDA.AS", asset_type="etf")]

    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    result = pipeline.ingest_market_data(
        conn, [], tracked, {"Euronext Amsterdam": ".AS"}, date(2026, 1, 1), date(2026, 1, 10)
    )

    assert result["rows_saved"] == 1
    assert save_calls == [("yfinance", "etf", ["IWDA.AS"])]


def test_ingest_market_data_dedupes_ticker_in_both_holdings_and_tracked(monkeypatch):
    fund = make_fund()
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []

    # BABA is both a fund holding and an explicitly tracked ticker -- must be fetched once, not
    # twice, and with the tracked tickers, which go first.
    monkeypatch.setattr(
        pipeline, "get_latest_tickers", lambda c, k: [("BABA", "NASDAQ"), ("AAPL", "NASDAQ")]
    )
    tracked = [make_tracked_ticker(ticker="BABA", asset_type="equity")]
    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    result = pipeline.ingest_market_data(
        conn, [fund], tracked, {"NASDAQ": None}, date(2026, 1, 1), date(2026, 1, 10)
    )

    assert result["rows_saved"] == 2
    assert [call[0] for call in fake_source.fetch_calls] == [["BABA"], ["AAPL"]]


def test_ingest_market_data_tracked_ticker_asset_type_wins_over_holdings_default(monkeypatch):
    fund = make_fund()
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []

    # A ticker that appears in fund holdings (which would default it to equity) but is
    # explicitly configured with a different asset_type in tracked_tickers -- the explicit
    # config wins.
    monkeypatch.setattr(pipeline, "get_latest_tickers", lambda c, k: [("WEIRD", "NASDAQ")])
    tracked = [make_tracked_ticker(ticker="WEIRD", asset_type="etf")]
    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    pipeline.ingest_market_data(
        conn, [fund], tracked, {"NASDAQ": None}, date(2026, 1, 1), date(2026, 1, 10)
    )

    assert save_calls == [("yfinance", "etf", ["WEIRD"])]


def test_ingest_market_data_groups_by_asset_type_for_separate_save_calls(monkeypatch):
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []
    tracked = [
        make_tracked_ticker(ticker="IWDA.AS", asset_type="etf"),
        make_tracked_ticker(ticker="BTC-USD", asset_type="crypto"),
    ]

    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    result = pipeline.ingest_market_data(conn, [], tracked, {}, date(2026, 1, 1), date(2026, 1, 10))

    assert result["rows_saved"] == 2
    assert sorted(save_calls) == sorted(
        [("yfinance", "etf", ["IWDA.AS"]), ("yfinance", "crypto", ["BTC-USD"])]
    )
    assert len(fake_source.fetch_calls) == 2


def test_ingest_market_data_dedupes_across_multiple_funds(monkeypatch):
    fund_a = make_fund(key="fund_a")
    fund_b = make_fund(key="fund_b")
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []

    def fake_get_latest_tickers(conn_arg, fund_key):
        return {
            "fund_a": [("AAPL", "NASDAQ"), ("MSFT", "NASDAQ")],
            "fund_b": [("AAPL", "NASDAQ"), ("NVDA", "NASDAQ")],
        }[fund_key]

    monkeypatch.setattr(pipeline, "get_latest_tickers", fake_get_latest_tickers)
    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    pipeline.ingest_market_data(
        conn, [fund_a, fund_b], [], {"NASDAQ": None}, date(2026, 1, 1), date(2026, 1, 10)
    )

    assert len(fake_source.fetch_calls) == 1
    assert fake_source.fetch_calls[0][0] == ["AAPL", "MSFT", "NVDA"]


def test_ingest_market_data_dedupes_on_resolved_suffixed_ticker(monkeypatch):
    fund_a = make_fund(key="fund_a")
    fund_b = make_fund(key="fund_b")
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []

    # Same raw ticker + exchange combo held by two funds -- must resolve to the same suffixed
    # ticker and be fetched once, proving dedup happens post-suffix, not pre-suffix.
    def fake_get_latest_tickers(conn_arg, fund_key):
        return {
            "fund_a": [("0700", "Hong Kong Exchanges And Clearing Ltd")],
            "fund_b": [("0700", "Hong Kong Exchanges And Clearing Ltd")],
        }[fund_key]

    monkeypatch.setattr(pipeline, "get_latest_tickers", fake_get_latest_tickers)
    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    pipeline.ingest_market_data(
        conn,
        [fund_a, fund_b],
        [],
        {"Hong Kong Exchanges And Clearing Ltd": ".HK"},
        date(2026, 1, 1),
        date(2026, 1, 10),
    )

    assert len(fake_source.fetch_calls) == 1
    assert fake_source.fetch_calls[0][0] == ["0700.HK"]


def test_ingest_market_data_strips_and_dedupes_raw_holdings_tickers(monkeypatch):
    fund = make_fund()
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []

    monkeypatch.setattr(
        pipeline,
        "get_latest_tickers",
        lambda c, k: [
            (" AAPL", "NASDAQ"),
            ("AAPL", "NASDAQ"),
            ("MSFT ", "NASDAQ"),
            ("", "NASDAQ"),
            (None, "NASDAQ"),
        ],
    )
    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    pipeline.ingest_market_data(
        conn, [fund], [], {"NASDAQ": None}, date(2026, 1, 1), date(2026, 1, 10)
    )

    assert fake_source.fetch_calls[0][0] == ["AAPL", "MSFT"]


def test_ingest_market_data_returns_zero_when_no_tickers():
    result = pipeline.ingest_market_data(object(), [], [], {}, date(2026, 1, 1), date(2026, 1, 10))

    assert result["rows_saved"] == 0


def test_ingest_market_data_returns_zero_when_source_has_no_data(monkeypatch):
    conn = object()

    class EmptyMarketDataSource:
        name = "empty_source"

        def fetch(self, tickers, start_date, end_date):
            return pd.DataFrame()

    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: EmptyMarketDataSource())
    save_calls = []
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda *a: save_calls.append(a) or len(a[-1])
    )

    result = pipeline.ingest_market_data(conn, [], tracked, {}, date(2026, 1, 1), date(2026, 1, 10))

    assert result["rows_saved"] == 0
    assert save_calls == []


def test_ingest_market_data_raises_on_unknown_market_data_source():
    tracked = [
        make_tracked_ticker(ticker="AAPL", asset_type="equity", price_source="unknown_source")
    ]

    with pytest.raises(ValueError, match="unknown_source"):
        pipeline.ingest_market_data(object(), [], tracked, {}, date(2026, 1, 1), date(2026, 1, 10))


def test_ingest_market_data_filters_to_only_tickers_when_given(monkeypatch):
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []
    tracked = [
        make_tracked_ticker(ticker="AAPL", asset_type="equity"),
        make_tracked_ticker(ticker="MSFT", asset_type="equity"),
        make_tracked_ticker(ticker="IWDA.AS", asset_type="etf"),
    ]

    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    result = pipeline.ingest_market_data(
        conn,
        [],
        tracked,
        {},
        date(2026, 1, 1),
        date(2026, 1, 10),
        only_tickers={"MSFT"},
    )

    assert result["rows_saved"] == 1
    assert save_calls == [("yfinance", "equity", ["MSFT"])]


def test_ingest_market_data_only_tickers_can_target_holdings_derived_suffixed_tickers(
    monkeypatch,
):
    fund = make_fund()
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []

    monkeypatch.setattr(
        pipeline,
        "get_latest_tickers",
        lambda c, k: [
            ("0700", "Hong Kong Exchanges And Clearing Ltd"),
            ("AAPL", "NASDAQ"),
        ],
    )
    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    pipeline.ingest_market_data(
        conn,
        [fund],
        [],
        {"Hong Kong Exchanges And Clearing Ltd": ".HK", "NASDAQ": None},
        date(2026, 1, 1),
        date(2026, 1, 10),
        only_tickers={"0700.HK"},
    )

    assert save_calls == [("yfinance", "equity", ["0700.HK"])]


def test_ingest_market_data_applies_ticker_overrides_for_holdings_derived_tickers(monkeypatch):
    fund = make_fund()
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []

    monkeypatch.setattr(
        pipeline,
        "get_latest_tickers",
        lambda c, k: [("BRKB", "New York Stock Exchange Inc.")],
    )
    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    pipeline.ingest_market_data(
        conn,
        [fund],
        [],
        {"New York Stock Exchange Inc.": None},
        date(2026, 1, 1),
        date(2026, 1, 10),
        ticker_overrides={"BRKB": "BRK-B"},
    )

    assert save_calls == [("yfinance", "equity", ["BRK-B"])]


def test_ingest_market_data_logs_run_summary(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    conn = object()
    fake_source = FakeMarketDataSource()
    save_calls = []
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    _patch_market_data_source(monkeypatch, fake_source, save_calls)

    pipeline.ingest_market_data(conn, [], tracked, {}, date(2026, 1, 1), date(2026, 1, 10))

    out = caplog.text
    assert "1" in out  # resolved ticker count appears somewhere in the summary
    assert "AAPL" not in out  # summary is count-based, not a per-ticker dump


def test_ingest_market_data_logs_no_data_distinctly(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    conn = object()

    class EmptyMarketDataSource:
        name = "empty_source"

        def fetch(self, tickers, start_date, end_date):
            return pd.DataFrame()

    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: EmptyMarketDataSource())
    monkeypatch.setattr(pipeline, "save_raw_market_data", lambda *a: len(a[-1]))

    pipeline.ingest_market_data(conn, [], tracked, {}, date(2026, 1, 1), date(2026, 1, 10))

    assert "no data" in caplog.text.lower()


class FlakyMarketDataSource:
    name = "yfinance"
    unreachable = frozenset()
    errored = frozenset()

    def __init__(self, *, fail_asset_types):
        self.fail_asset_types = fail_asset_types
        self.fetch_calls = []

    def fetch(self, tickers, start_date, end_date):
        self.fetch_calls.append(sorted(tickers))
        if any(t.startswith("FAIL") for t in tickers):
            raise RuntimeError("yfinance exploded")
        return pd.DataFrame({"ticker": tickers, "price_date": [start_date] * len(tickers)})


def test_ingest_market_data_continues_after_one_group_fails(monkeypatch, caplog):
    conn = object()
    fake_source = FlakyMarketDataSource(fail_asset_types={"etf"})
    save_calls = []
    tracked = [
        make_tracked_ticker(ticker="FAIL.AS", asset_type="etf"),
        make_tracked_ticker(ticker="BTC-USD", asset_type="crypto"),
    ]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(
        pipeline,
        "save_raw_market_data",
        lambda conn_arg, source, asset_type, df: save_calls.append(asset_type) or len(df),
    )

    with caplog.at_level(logging.WARNING):
        result = pipeline.ingest_market_data(
            conn, [], tracked, {}, date(2026, 1, 1), date(2026, 1, 10)
        )

    assert save_calls == ["crypto"]  # the healthy group still landed
    assert result["rows_saved"] == 1
    assert "FAIL.AS" in caplog.text or "etf" in caplog.text


def test_ingest_market_data_reports_failed_groups_in_the_summary(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    conn = object()
    fake_source = FlakyMarketDataSource(fail_asset_types={"etf"})
    tracked = [
        make_tracked_ticker(ticker="FAIL.AS", asset_type="etf"),
        make_tracked_ticker(ticker="BTC-USD", asset_type="crypto"),
    ]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(pipeline, "save_raw_market_data", lambda conn_arg, source, at, df: len(df))

    pipeline.ingest_market_data(conn, [], tracked, {}, date(2026, 1, 1), date(2026, 1, 10))

    # A partial run must not read as a clean one.
    assert "1 group(s) failed" in caplog.text


def test_a_failed_group_logs_its_traceback(monkeypatch, caplog):
    # Without exc_info the log says a group failed but not where, and these run unattended
    # where the log is all you get.
    caplog.set_level(logging.WARNING)
    fake_source = FlakyMarketDataSource(fail_asset_types={"etf"})
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(pipeline, "save_raw_market_data", lambda conn, source, at, df: len(df))

    pipeline.ingest_market_data(
        object(),
        [],
        [make_tracked_ticker(ticker="FAIL.AS", asset_type="etf")],
        {},
        date(2026, 1, 1),
        date(2026, 1, 10),
    )

    record = next(r for r in caplog.records if "failed" in r.message)
    assert record.exc_info is not None, "traceback was dropped"


def test_ingest_market_data_warns_when_a_requested_ticker_matches_nothing(monkeypatch, caplog):
    # A typo'd --ticker and a genuinely empty universe both end with zero tickers; they must
    # not look the same in the output.
    conn = object()
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]
    _patch_market_data_source(monkeypatch, FakeMarketDataSource(), [])

    with caplog.at_level(logging.WARNING):
        pipeline.ingest_market_data(
            conn,
            [],
            tracked,
            {},
            date(2026, 1, 1),
            date(2026, 1, 10),
            only_tickers={"AAPL", "TYPO", "ALSO-WRONG"},
        )

    assert "TYPO" in caplog.text
    assert "ALSO-WRONG" in caplog.text
    assert "AAPL" not in caplog.text  # the one that did match isn't an anomaly


def test_requesting_a_ticker_that_matches_nothing_is_a_failure_not_a_quiet_success(monkeypatch):
    # Asking for a specific ticker and getting nothing is not "there was nothing to do" -- the
    # run did not do the thing it was asked to. Reported as nothing_to_do it would show green
    # in Airflow, which is precisely the silent success this contract exists to prevent.
    _patch_market_data_source(monkeypatch, FakeMarketDataSource(), [])
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    result = pipeline.ingest_market_data(
        object(), [], tracked, {}, date(2026, 1, 1), date(2026, 1, 10), only_tickers={"NOPE"}
    )

    assert result["status"] == "partial"
    assert result["tickers_unmatched"] == 1


def test_a_partly_matching_ticker_request_still_prices_what_did_match(monkeypatch):
    save_calls = []
    _patch_market_data_source(monkeypatch, FakeMarketDataSource(), save_calls)
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    result = pipeline.ingest_market_data(
        object(),
        [],
        tracked,
        {},
        date(2026, 1, 1),
        date(2026, 1, 10),
        only_tickers={"AAPL", "NOPE"},
    )

    assert save_calls == [("yfinance", "equity", ["AAPL"])]  # the real one still ran
    assert result["rows_saved"] == 1
    assert result["tickers_unmatched"] == 1
    assert result["status"] == "partial"  # but the run is not clean


def test_an_empty_universe_with_no_ticker_filter_is_still_nothing_to_do():
    result = pipeline.ingest_market_data(object(), [], [], {}, date(2026, 1, 1), date(2026, 1, 10))

    assert result["status"] == "nothing_to_do"
    assert result["tickers_unmatched"] == 0


def _ok_ingest(monkeypatch, tracked=None, **kwargs):
    _patch_market_data_source(monkeypatch, FakeMarketDataSource(), [])
    tracked = tracked or [make_tracked_ticker(ticker="AAPL", asset_type="equity")]
    return pipeline.ingest_market_data(
        object(), [], tracked, {}, date(2026, 1, 1), date(2026, 1, 10), **kwargs
    )


def test_ingest_result_reports_counts_and_ok_status(monkeypatch):
    result = _ok_ingest(
        monkeypatch,
        tracked=[
            make_tracked_ticker(ticker="AAPL", asset_type="equity"),
            make_tracked_ticker(ticker="BTC-USD", asset_type="crypto"),
        ],
    )

    assert result["status"] == "ok"
    assert result["tickers_resolved"] == 2
    assert result["groups"] == 2
    assert result["groups_failed"] == 0
    assert result["rows_saved"] == 2


def test_ingest_result_distinguishes_nothing_to_do_from_a_failed_run(monkeypatch):
    nothing = pipeline.ingest_market_data(object(), [], [], {}, date(2026, 1, 1), date(2026, 1, 10))

    assert nothing["status"] == "nothing_to_do"
    assert nothing["tickers_resolved"] == 0
    assert nothing["rows_saved"] == 0

    fake_source = FlakyMarketDataSource(fail_asset_types={"etf"})
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(pipeline, "save_raw_market_data", lambda conn, source, at, df: len(df))
    partial = pipeline.ingest_market_data(
        object(),
        [],
        [
            make_tracked_ticker(ticker="FAIL.AS", asset_type="etf"),
            make_tracked_ticker(ticker="BTC-USD", asset_type="crypto"),
        ],
        {},
        date(2026, 1, 1),
        date(2026, 1, 10),
    )

    # Both saved-nothing-of-note runs, but only one of them went wrong.
    assert partial["status"] == "partial"
    assert partial["groups_failed"] == 1
    assert partial["rows_saved"] == 1


# --- post-split history refresh -----------------------------------------------------------------
#
# Yahoo restates a ticker's *entire* price and dividend history into the new post-split scale
# (verified against stored data: AAPL's 2020-08-28 close reads 124.8075, a quarter of the 499.23
# it actually traded at). The daily ingest only re-fetches a rolling window, so without an
# explicit refresh the rows outside that window keep the old scale and the series ends up on two
# scales at once -- a ~4x cliff that reads as a several-hundred-percent one-day return.
#
# So a ticker with a new split is written only as a whole restated history, or not at all.


class SplitAwareMarketDataSource:
    """Shaped like the real source's output, with a controllable stock_splits column."""

    name = "yfinance"
    unreachable = frozenset()
    errored = frozenset()

    def __init__(self, *, splits_on=None, fail_tickers=None, empty_tickers=None):
        self.splits_on = splits_on or {}
        self.fail_tickers = fail_tickers or set()
        self.empty_tickers = empty_tickers or set()
        self.fetch_calls = []

    def fetch(self, tickers, start_date, end_date):
        self.fetch_calls.append((sorted(tickers), start_date, end_date))
        if any(t in self.fail_tickers for t in tickers):
            raise RuntimeError("fetch exploded")
        kept = [t for t in tickers if t not in self.empty_tickers]
        if not kept:
            return pd.DataFrame(columns=["ticker", "price_date", "stock_splits"])
        return pd.DataFrame(
            {
                "ticker": kept,
                "price_date": [start_date] * len(kept),
                "stock_splits": [self.splits_on.get(t, 0.0) for t in kept],
            }
        )


class RefreshOnlyFailure(SplitAwareMarketDataSource):
    """The window fetch works, the full-history one doesn't: what rate limiting looks like."""

    def fetch(self, tickers, start_date, end_date):
        if start_date < date(2026, 1, 1):
            self.fetch_calls.append((sorted(tickers), start_date, end_date))
            raise RuntimeError("rate limited")
        return super().fetch(tickers, start_date, end_date)


def _run_ingest_with_splits(
    monkeypatch,
    source,
    tracked,
    *,
    floors,
    save=None,
    start=None,
    stored_splits=None,
    stored_dates=None,
):
    save_calls = []

    def fake_save(conn_arg, source_name, asset_type, df):
        save_calls.append((source_name, asset_type, sorted(df["ticker"])))
        if save is not None:
            return save(df)
        return len(df)

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: source)
    monkeypatch.setattr(pipeline, "save_raw_market_data", fake_save)
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda c, s, t: floors)
    monkeypatch.setattr(pipeline, "get_split_dates", lambda c, s, t: stored_splits or {})
    monkeypatch.setattr(
        pipeline, "get_close_dates", lambda c, s, t: (stored_dates or {}).get(t, set())
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    result = pipeline.ingest_market_data(
        object(), [], tracked, {}, start or date(2026, 1, 1), date(2026, 1, 8)
    )
    return result, save_calls


def test_ingest_refetches_full_history_for_a_ticker_that_just_split(monkeypatch):
    source = SplitAwareMarketDataSource(splits_on={"AAPL": 4.0})
    tracked = [
        make_tracked_ticker(ticker="AAPL", asset_type="equity"),
        make_tracked_ticker(ticker="MSFT", asset_type="equity"),
    ]

    _run_ingest_with_splits(monkeypatch, source, tracked, floors={"AAPL": date(1980, 12, 12)})

    # The normal group fetch, then a full-history refetch for the split ticker only -- back to
    # its earliest stored date, so every stale-scale row gets rewritten.
    assert source.fetch_calls == [
        (["AAPL", "MSFT"], date(2026, 1, 1), date(2026, 1, 8)),
        (["AAPL"], date(1980, 12, 12), date(2026, 1, 8)),
    ]


def test_ingest_does_not_refetch_when_no_ticker_split(monkeypatch):
    # The overwhelmingly common path: it must stay one fetch per group, with no extra database
    # round trip to look up floors either.
    source = SplitAwareMarketDataSource()
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]
    floor_lookups = []

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: source)
    monkeypatch.setattr(pipeline, "save_raw_market_data", lambda c, s, a, df: len(df))
    monkeypatch.setattr(
        pipeline,
        "get_earliest_dates",
        lambda c, s, t: floor_lookups.append(t) or {},
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.ingest_market_data(object(), [], tracked, {}, date(2026, 1, 1), date(2026, 1, 8))

    assert len(source.fetch_calls) == 1
    assert floor_lookups == []


def test_ingest_refetches_after_a_reverse_split(monkeypatch):
    # 193 reverse splits are already in the stored data, so this is not a hypothetical shape.
    source = SplitAwareMarketDataSource(splits_on={"XYZ": 0.25})
    tracked = [make_tracked_ticker(ticker="XYZ", asset_type="equity")]

    _run_ingest_with_splits(monkeypatch, source, tracked, floors={"XYZ": date(2000, 1, 1)})

    assert len(source.fetch_calls) == 2
    assert source.fetch_calls[1] == (["XYZ"], date(2000, 1, 1), date(2026, 1, 8))


def test_ingest_refetches_every_ticker_that_split_on_the_same_day(monkeypatch):
    source = SplitAwareMarketDataSource(splits_on={"AAPL": 4.0, "NVDA": 10.0})
    tracked = [
        make_tracked_ticker(ticker="AAPL", asset_type="equity"),
        make_tracked_ticker(ticker="NVDA", asset_type="equity"),
        make_tracked_ticker(ticker="MSFT", asset_type="equity"),
    ]

    _run_ingest_with_splits(
        monkeypatch,
        source,
        tracked,
        floors={"AAPL": date(1980, 12, 12), "NVDA": date(1999, 1, 22)},
    )

    refetched = [call[0] for call in source.fetch_calls[1:]]
    assert refetched == [["AAPL"], ["NVDA"]]


def test_ingest_skips_refresh_when_all_stored_history_is_inside_the_ingest_window(monkeypatch):
    # A ticker first seen this week has nothing older than the window that could still be on the
    # old scale -- re-fetching it would be a wasted request against a rate-limited API.
    source = SplitAwareMarketDataSource(splits_on={"NEW": 2.0})
    tracked = [make_tracked_ticker(ticker="NEW", asset_type="equity")]

    _run_ingest_with_splits(monkeypatch, source, tracked, floors={"NEW": date(2026, 1, 3)})

    assert len(source.fetch_calls) == 1


def test_ingest_saves_the_refreshed_history_under_the_same_source_and_asset_type(monkeypatch):
    source = SplitAwareMarketDataSource(splits_on={"BTC-USD": 2.0})
    tracked = [make_tracked_ticker(ticker="BTC-USD", asset_type="crypto")]

    _, save_calls = _run_ingest_with_splits(
        monkeypatch, source, tracked, floors={"BTC-USD": date(2015, 1, 1)}
    )

    assert save_calls == [("yfinance", "crypto", ["BTC-USD"])]


def test_ingest_counts_refreshed_rows_in_the_runs_total(monkeypatch):
    source = SplitAwareMarketDataSource(splits_on={"AAPL": 4.0})
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    result, _ = _run_ingest_with_splits(
        monkeypatch, source, tracked, floors={"AAPL": date(1980, 12, 12)}
    )

    # The refresh's row only: the daily window is part of the restated history, not saved apart.
    assert result["rows_saved"] == 1
    assert result["splits_refreshed"] == 1
    assert result["splits_refresh_failed"] == 0


def test_ingest_sleeps_between_split_refresh_fetches(monkeypatch):
    # Index-wide events make several tickers split on one day; a burst of unspaced full-history
    # fetches is exactly what trips yfinance's rate limiter.
    source = SplitAwareMarketDataSource(splits_on={"AAPL": 4.0, "NVDA": 10.0})
    tracked = [
        make_tracked_ticker(ticker="AAPL", asset_type="equity"),
        make_tracked_ticker(ticker="NVDA", asset_type="equity"),
    ]
    sleeps = []

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: source)
    monkeypatch.setattr(pipeline, "save_raw_market_data", lambda c, s, a, df: len(df))
    monkeypatch.setattr(
        pipeline,
        "get_earliest_dates",
        lambda c, s, t: {"AAPL": date(1980, 12, 12), "NVDA": date(1999, 1, 22)},
    )
    monkeypatch.setattr(pipeline, "get_split_dates", lambda c, s, t: {})
    monkeypatch.setattr(pipeline, "get_close_dates", lambda c, s, t: set())
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: sleeps.append(s))

    pipeline.ingest_market_data(object(), [], tracked, {}, date(2026, 1, 1), date(2026, 1, 8))

    assert sleeps == [
        pipeline.SPLIT_REFRESH_DELAY_SECONDS,
        pipeline.SPLIT_REFRESH_DELAY_SECONDS,
    ]


def test_a_failed_split_refresh_saves_the_healthy_tickers_and_nothing_for_the_split_one(
    monkeypatch,
):
    # Saving the split ticker's window without its history would leave it on two scales, which any
    # later returns rebuild would publish.
    source = RefreshOnlyFailure(splits_on={"AAPL": 4.0})
    tracked = [
        make_tracked_ticker(ticker="AAPL", asset_type="equity"),
        make_tracked_ticker(ticker="MSFT", asset_type="equity"),
    ]

    result, save_calls = _run_ingest_with_splits(
        monkeypatch, source, tracked, floors={"AAPL": date(1980, 12, 12)}
    )

    assert save_calls == [("yfinance", "equity", ["MSFT"])]
    assert result["rows_saved"] == 1
    assert result["splits_refreshed"] == 0
    assert result["splits_refresh_failed"] == 1
    assert result["status"] == "partial"


def test_a_run_whose_only_ticker_is_withheld_reports_partial_with_zero_rows(monkeypatch):
    source = RefreshOnlyFailure(splits_on={"AAPL": 4.0})
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    result, save_calls = _run_ingest_with_splits(
        monkeypatch, source, tracked, floors={"AAPL": date(1980, 12, 12)}
    )

    assert save_calls == []
    assert result["rows_saved"] == 0
    assert result["status"] == "partial"


def test_a_split_that_is_already_stored_is_not_refetched(monkeypatch):
    # The split day stays in the rolling window for a week. Restating the history again on each of
    # those runs costs a whole-history request, and a rate-limited one would withhold a good ticker.
    source = RefreshOnlyFailure(splits_on={"AAPL": 4.0})
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    result, save_calls = _run_ingest_with_splits(
        monkeypatch,
        source,
        tracked,
        floors={"AAPL": date(1980, 12, 12)},
        stored_splits={"AAPL": {date(2026, 1, 1)}},
    )

    assert len(source.fetch_calls) == 1
    assert save_calls == [("yfinance", "equity", ["AAPL"])]
    assert result["status"] == "ok"


def test_a_second_split_is_restated_even_when_an_earlier_one_is_stored(monkeypatch):
    source = SplitAwareMarketDataSource(splits_on={"AAPL": 4.0})
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    result, _ = _run_ingest_with_splits(
        monkeypatch,
        source,
        tracked,
        floors={"AAPL": date(1980, 12, 12)},
        stored_splits={"AAPL": {date(2025, 12, 30)}},
    )

    assert result["splits_refreshed"] == 1


def test_a_failed_split_refresh_warns_with_the_ticker_and_how_to_retry_it(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    source = RefreshOnlyFailure(splits_on={"AAPL": 4.0})
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    _run_ingest_with_splits(
        monkeypatch,
        source,
        tracked,
        floors={"AAPL": date(1980, 12, 12)},
        stored_dates={"AAPL": {date(1980, 12, 12), date(2025, 12, 31)}},
    )

    assert "AAPL" in caplog.text
    assert "split" in caplog.text.lower()
    assert "2025-12-31" in caplog.text  # the last good date, which is what it keeps serving
    assert "ingest-market-data --ticker AAPL" in caplog.text


def test_a_restated_history_missing_a_stored_date_is_withheld(monkeypatch, caplog):
    # The missing date's stored row would keep the old scale beside the restated ones.
    caplog.set_level(logging.WARNING)
    source = SplitAwareMarketDataSource(splits_on={"AAPL": 4.0})
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    result, save_calls = _run_ingest_with_splits(
        monkeypatch,
        source,
        tracked,
        floors={"AAPL": date(1980, 12, 12)},
        stored_dates={"AAPL": {date(1980, 12, 12), date(2005, 7, 28)}},
    )

    assert save_calls == []
    assert result["splits_refresh_failed"] == 1
    assert result["status"] == "partial"
    assert "2005-07-28" in caplog.text
    # A forced backfill only upserts, so it would save exactly the mixed history withheld here.
    assert "do not run backfill-market-data --force-refresh" in caplog.text


class UnstorableRowSource(SplitAwareMarketDataSource):
    """The restated history has every date, but one adj_close is too large for its column."""

    def fetch(self, tickers, start_date, end_date):
        data = super().fetch(tickers, start_date, end_date)
        data["adj_close"] = 1e15 if start_date < date(2026, 1, 1) else 25.0
        return data


def test_a_restated_row_that_cannot_be_stored_withholds_the_ticker(monkeypatch, caplog):
    # The save drops such a row and commits the rest, so the stored one would keep the old scale.
    caplog.set_level(logging.WARNING)
    source = UnstorableRowSource(splits_on={"AAPL": 4.0})
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    result, save_calls = _run_ingest_with_splits(
        monkeypatch,
        source,
        tracked,
        floors={"AAPL": date(1980, 12, 12)},
        stored_dates={"AAPL": {date(1980, 12, 12)}},
    )

    assert save_calls == []
    assert result["splits_refresh_failed"] == 1
    assert "1980-12-12" in caplog.text


def test_a_restated_row_that_was_never_stored_does_not_withhold_the_ticker(monkeypatch):
    # Nothing on the old scale is left behind, and the provider may never fix a garbage value.
    source = UnstorableRowSource(splits_on={"AAPL": 4.0})
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    result, _ = _run_ingest_with_splits(
        monkeypatch, source, tracked, floors={"AAPL": date(1980, 12, 12)}
    )

    assert result["splits_refreshed"] == 1


def test_a_split_refresh_that_cannot_be_saved_is_isolated_too(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    source = SplitAwareMarketDataSource(splits_on={"AAPL": 4.0, "NVDA": 10.0})
    tracked = [
        make_tracked_ticker(ticker="AAPL", asset_type="equity"),
        make_tracked_ticker(ticker="MSFT", asset_type="equity"),
        make_tracked_ticker(ticker="NVDA", asset_type="equity"),
    ]

    def save(df):
        if "AAPL" in set(df["ticker"]):
            raise RuntimeError("numeric field overflow")
        return len(df)

    result, _ = _run_ingest_with_splits(
        monkeypatch,
        source,
        tracked,
        floors={"AAPL": date(1980, 12, 12), "NVDA": date(1999, 1, 22)},
        save=save,
    )

    assert result["rows_saved"] == 2
    assert result["splits_refreshed"] == 1
    assert result["splits_refresh_failed"] == 1
    assert "AAPL" in caplog.text


# --- backfill_market_data ----------------------------------------------------------------------


class FakeSingleMarketDataSource:
    name = "yfinance"
    errored = frozenset()
    unreachable = frozenset()  # never fails to reach the provider

    def __init__(self, *, fail_tickers=None):
        self.fetch_calls = []
        self.fail_tickers = fail_tickers or set()

    def fetch(self, tickers, start_date, end_date):
        ticker = tickers[0]
        self.fetch_calls.append((ticker, start_date, end_date))
        if ticker in self.fail_tickers:
            raise RuntimeError(f"{ticker} failed")
        return pd.DataFrame({"ticker": [ticker], "price_date": [start_date]})


def test_backfill_silences_yfinances_own_noisy_no_data_logging(monkeypatch):
    # yfinance logs an ERROR-level "Failed download"/"Data doesn't exist" message via its own
    # 'yfinance' logger every time a fetch returns empty -- which, during a backfill, is the
    # expected outcome for every ticker once it's requested back past that ticker's actual
    # listing date. That noise drowns out our own clean per-ticker progress lines, so backfill
    # raises the yfinance logger's level instead of leaving it at the default.
    yf_logger = logging.getLogger("yfinance")
    original_level = yf_logger.level
    yf_logger.setLevel(logging.NOTSET)

    conn = object()
    # Observed from inside the fetch, not after the run: the silencing is scoped to the
    # backfill, so "still silenced afterwards" would be the leak, not the feature.
    levels_during_fetch = []

    class LevelObservingSource(FakeSingleMarketDataSource):
        def fetch(self, tickers, start_date, end_date):
            levels_during_fetch.append(logging.getLogger("yfinance").level)
            return super().fetch(tickers, start_date, end_date)

    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", LevelObservingSource)
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda conn, source, tickers: {})
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    try:
        pipeline.backfill_market_data(
            conn, [], tracked, {}, date(1900, 1, 1), date(2026, 1, 1), delay_seconds=0
        )

        assert levels_during_fetch == [logging.CRITICAL]
    finally:
        yf_logger.setLevel(original_level)


def test_backfill_restores_the_yfinance_logger_level_afterwards(monkeypatch):
    yf_logger = logging.getLogger("yfinance")
    original_level = yf_logger.level
    yf_logger.setLevel(logging.INFO)

    monkeypatch.setitem(
        pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: FakeSingleMarketDataSource()
    )
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda conn, source, tickers: {})
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    try:
        pipeline.backfill_market_data(
            object(),
            [],
            [make_tracked_ticker(ticker="AAPL", asset_type="equity")],
            {},
            None,
            date(2026, 1, 1),
            delay_seconds=0,
        )

        assert yf_logger.level == logging.INFO
    finally:
        yf_logger.setLevel(original_level)


def test_backfill_restores_the_yfinance_logger_level_even_when_the_run_raises(monkeypatch):
    yf_logger = logging.getLogger("yfinance")
    original_level = yf_logger.level
    yf_logger.setLevel(logging.INFO)

    def exploding_resolver(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(pipeline, "_resolve_priceable_tickers", exploding_resolver)

    try:
        with pytest.raises(RuntimeError):
            pipeline.backfill_market_data(
                object(), [], [], {}, None, date(2026, 1, 1), delay_seconds=0
            )

        assert yf_logger.level == logging.INFO
    finally:
        yf_logger.setLevel(original_level)


def test_backfill_fetches_full_range_when_no_existing_data(monkeypatch):
    conn = object()
    fake_source = FakeSingleMarketDataSource()
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda conn, source, tickers: {})
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.backfill_market_data(
        conn, [], tracked, {}, date(1900, 1, 1), date(2026, 1, 1), delay_seconds=0
    )

    assert fake_source.fetch_calls == [("AAPL", date(1900, 1, 1), date(2026, 1, 1))]


def test_backfill_fetches_only_gap_before_existing_floor(monkeypatch):
    conn = object()
    fake_source = FakeSingleMarketDataSource()
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(
        pipeline,
        "get_earliest_dates",
        lambda conn, source, tickers: {"AAPL": date(2010, 1, 1)},
    )
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.backfill_market_data(
        conn, [], tracked, {}, date(1900, 1, 1), date(2026, 1, 1), delay_seconds=0
    )

    # fetch()'s end is exclusive, so passing the floor itself already stops the day before
    # it -- no -1 day adjustment (that would silently drop the trading day right before it).
    assert fake_source.fetch_calls == [("AAPL", date(1900, 1, 1), date(2010, 1, 1))]


def test_backfill_skips_ticker_already_covered_to_earliest_date(monkeypatch):
    conn = object()
    fake_source = FakeSingleMarketDataSource()
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(
        pipeline,
        "get_earliest_dates",
        lambda conn, source, tickers: {"AAPL": date(1900, 1, 1)},
    )
    save_calls = []
    monkeypatch.setattr(pipeline, "save_raw_market_data", lambda *a: save_calls.append(a))
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    result = pipeline.backfill_market_data(
        conn, [], tracked, {}, date(1900, 1, 1), date(2026, 1, 1), delay_seconds=0
    )

    assert fake_source.fetch_calls == []
    assert save_calls == []
    assert result["rows_saved"] == 0


def test_backfill_sleeps_after_fetched_and_failed_tickers_not_after_skips(monkeypatch):
    conn = object()
    fake_source = FakeSingleMarketDataSource(fail_tickers={"BAD"})
    tracked = [
        make_tracked_ticker(ticker="AAPL", asset_type="equity"),
        make_tracked_ticker(ticker="BAD", asset_type="equity"),
        make_tracked_ticker(ticker="COVERED", asset_type="equity"),
    ]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(
        pipeline,
        "get_earliest_dates",
        lambda conn, source, tickers: {"COVERED": date(1900, 1, 1)},
    )
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    sleep_calls = []
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: sleep_calls.append(s))

    pipeline.backfill_market_data(
        conn, [], tracked, {}, date(1900, 1, 1), date(2026, 1, 1), delay_seconds=5
    )

    # AAPL (fetched successfully) and BAD (failed) both sleep; COVERED (skipped) does not.
    assert sleep_calls == [5, 5]


def test_backfill_continues_after_one_ticker_fails(monkeypatch):
    conn = object()
    fake_source = FakeSingleMarketDataSource(fail_tickers={"BAD"})
    tracked = [
        make_tracked_ticker(ticker="BAD", asset_type="equity"),
        make_tracked_ticker(ticker="GOOD", asset_type="equity"),
    ]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda conn, source, tickers: {})
    save_calls = []
    monkeypatch.setattr(
        pipeline,
        "save_raw_market_data",
        lambda conn, source, asset_type, df: save_calls.append(df) or len(df),
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    result = pipeline.backfill_market_data(
        conn, [], tracked, {}, date(1900, 1, 1), date(2026, 1, 1), delay_seconds=0
    )

    assert result["rows_saved"] == 1  # only GOOD saved
    assert len(save_calls) == 1


def test_backfill_continues_after_one_ticker_fails_to_save(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    conn = object()
    fake_source = FakeSingleMarketDataSource()
    tracked = [
        make_tracked_ticker(ticker="BAD", asset_type="equity"),
        make_tracked_ticker(ticker="GOOD", asset_type="equity"),
    ]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda conn, source, tickers: {})

    def fake_save(conn, source, asset_type, df):
        if df["ticker"].iloc[0] == "BAD":
            raise RuntimeError("numeric field overflow")
        return len(df)

    monkeypatch.setattr(pipeline, "save_raw_market_data", fake_save)
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    result = pipeline.backfill_market_data(
        conn, [], tracked, {}, date(1900, 1, 1), date(2026, 1, 1), delay_seconds=0
    )

    assert result["rows_saved"] == 1  # only GOOD saved
    assert result["tickers_failed"] == 1
    record = next(r for r in caplog.records if "BAD" in r.message and "failed" in r.message)
    assert record.exc_info is not None, "traceback was dropped"


def test_a_failed_backfill_ticker_logs_its_traceback(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    monkeypatch.setitem(
        pipeline.MARKET_DATA_SOURCES,
        "yfinance",
        lambda: FakeSingleMarketDataSource(fail_tickers={"BAD"}),
    )
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda conn, source, tickers: {})
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.backfill_market_data(
        object(),
        [],
        [make_tracked_ticker(ticker="BAD", asset_type="equity")],
        {},
        None,
        date(2026, 1, 1),
        delay_seconds=0,
    )

    record = next(r for r in caplog.records if "failed" in r.message)
    assert record.exc_info is not None, "traceback was dropped"


def test_backfill_groups_by_source_and_type_and_queries_floors_per_group(monkeypatch):
    conn = object()
    fake_source = FakeSingleMarketDataSource()
    tracked = [
        make_tracked_ticker(ticker="IWDA.AS", asset_type="etf"),
        make_tracked_ticker(ticker="BTC-USD", asset_type="crypto"),
    ]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    floor_calls = []

    def fake_floors(conn, source, tickers):
        floor_calls.append((source, sorted(tickers)))
        return {}

    monkeypatch.setattr(pipeline, "get_earliest_dates", fake_floors)
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.backfill_market_data(
        conn, [], tracked, {}, date(1900, 1, 1), date(2026, 1, 1), delay_seconds=0
    )

    assert sorted(floor_calls) == sorted([("yfinance", ["BTC-USD"]), ("yfinance", ["IWDA.AS"])])


def test_backfill_reads_floors_under_the_same_source_identifier_it_writes(monkeypatch):
    # The registry key and the source class's .name are two different strings that happen to
    # agree today. Reading floors under one and writing rows under the other means a source
    # registered under a differing key never sees its own stored data -- so it re-fetches its
    # full history on every run, forever.
    class AltNamedSource(FakeSingleMarketDataSource):
        name = "alt-source-name"

    floor_queries = []
    save_sources = []

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "alt-registry-key", AltNamedSource)
    monkeypatch.setattr(
        pipeline,
        "get_earliest_dates",
        lambda conn, source, tickers: floor_queries.append(source) or {},
    )
    monkeypatch.setattr(
        pipeline,
        "save_raw_market_data",
        lambda conn, source, asset_type, df: save_sources.append(source) or len(df),
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.backfill_market_data(
        object(),
        [],
        [make_tracked_ticker(ticker="AAPL", asset_type="equity", price_source="alt-registry-key")],
        {},
        None,
        date(2026, 1, 1),
        delay_seconds=0,
    )

    assert floor_queries == save_sources


def test_backfill_raises_on_unknown_market_data_source():
    tracked = [
        make_tracked_ticker(ticker="AAPL", asset_type="equity", price_source="unknown_source")
    ]

    with pytest.raises(ValueError, match="unknown_source"):
        pipeline.backfill_market_data(
            object(), [], tracked, {}, date(1900, 1, 1), date(2026, 1, 1), delay_seconds=0
        )


def test_backfill_returns_zero_when_no_tickers():
    result = pipeline.backfill_market_data(
        object(), [], [], {}, date(1900, 1, 1), date(2026, 1, 1), delay_seconds=0
    )

    assert result["rows_saved"] == 0


def test_backfill_says_so_when_nothing_resolves(caplog):
    caplog.set_level(logging.INFO)
    result = pipeline.backfill_market_data(
        object(), [], [], {}, None, date(2026, 1, 1), delay_seconds=0
    )

    assert result["rows_saved"] == 0
    assert "nothing to do" in caplog.text.lower()


def test_backfill_filters_to_only_tickers_when_given(monkeypatch):
    conn = object()
    fake_source = FakeSingleMarketDataSource()
    tracked = [
        make_tracked_ticker(ticker="AAPL", asset_type="equity"),
        make_tracked_ticker(ticker="MSFT", asset_type="equity"),
        make_tracked_ticker(ticker="IWDA.AS", asset_type="etf"),
    ]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda conn, source, tickers: {})
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.backfill_market_data(
        conn,
        [],
        tracked,
        {},
        date(1900, 1, 1),
        date(2026, 1, 1),
        delay_seconds=0,
        only_tickers={"MSFT"},
    )

    assert [call[0] for call in fake_source.fetch_calls] == ["MSFT"]


def test_backfill_only_tickers_can_target_holdings_derived_suffixed_tickers(monkeypatch):
    fund = make_fund()
    conn = object()
    fake_source = FakeSingleMarketDataSource()

    monkeypatch.setattr(
        pipeline,
        "get_latest_tickers",
        lambda c, k: [
            ("0700", "Hong Kong Exchanges And Clearing Ltd"),
            ("AAPL", "NASDAQ"),
        ],
    )
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda conn, source, tickers: {})
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.backfill_market_data(
        conn,
        [fund],
        [],
        {"Hong Kong Exchanges And Clearing Ltd": ".HK", "NASDAQ": None},
        date(1900, 1, 1),
        date(2026, 1, 1),
        delay_seconds=0,
        only_tickers={"0700.HK"},
    )

    assert [call[0] for call in fake_source.fetch_calls] == ["0700.HK"]


def test_backfill_applies_ticker_overrides_for_holdings_derived_tickers(monkeypatch):
    fund = make_fund()
    conn = object()
    fake_source = FakeSingleMarketDataSource()

    monkeypatch.setattr(
        pipeline,
        "get_latest_tickers",
        lambda c, k: [("BRKB", "New York Stock Exchange Inc.")],
    )
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda conn, source, tickers: {})
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.backfill_market_data(
        conn,
        [fund],
        [],
        {"New York Stock Exchange Inc.": None},
        date(1900, 1, 1),
        date(2026, 1, 1),
        delay_seconds=0,
        ticker_overrides={"BRKB": "BRK-B"},
    )

    assert [call[0] for call in fake_source.fetch_calls] == ["BRK-B"]


def test_backfill_warns_when_a_requested_ticker_matches_nothing(monkeypatch, caplog):
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda conn, source, tickers: {})
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)
    monkeypatch.setitem(
        pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: FakeSingleMarketDataSource()
    )

    with caplog.at_level(logging.WARNING):
        pipeline.backfill_market_data(
            object(),
            [],
            [make_tracked_ticker(ticker="AAPL", asset_type="equity")],
            {},
            None,
            date(2026, 1, 1),
            delay_seconds=0,
            only_tickers={"NOPE"},
        )

    assert "NOPE" in caplog.text


def test_backfill_reports_unmatched_ticker_requests_the_same_way(monkeypatch):
    monkeypatch.setitem(
        pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: FakeSingleMarketDataSource()
    )
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda conn, source, tickers: {})
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    result = pipeline.backfill_market_data(
        object(),
        [],
        [make_tracked_ticker(ticker="AAPL", asset_type="equity")],
        {},
        None,
        date(2026, 1, 1),
        delay_seconds=0,
        only_tickers={"NOPE"},
    )

    assert result["status"] == "partial"
    assert result["tickers_unmatched"] == 1


# --- backfill resume semantics (earliest_date omitted) ---------------------------------------
#
# yfinance returns a ticker's whole requested range in one call, so a ticker either got its full
# history or none of it -- resume granularity is already per-ticker. That makes "has any stored
# rows" a sound "already done" signal, and it's what makes a rerun cheap. Passing an explicit
# earliest_date opts back into gap-filling, for deliberately reaching further back than a
# previous run did.


def test_backfill_without_earliest_date_skips_tickers_that_already_have_rows(monkeypatch):
    conn = object()
    fake_source = FakeSingleMarketDataSource()
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(
        pipeline,
        "get_earliest_dates",
        # AAPL's real listing date -- still far above any sane explicit earliest_date, which is
        # exactly why the old `fetch_end <= earliest_date` skip never fired on a rerun.
        lambda conn, source, tickers: {"AAPL": date(1980, 12, 12)},
    )
    save_calls = []
    monkeypatch.setattr(pipeline, "save_raw_market_data", lambda *a: save_calls.append(a))
    sleeps = []
    monkeypatch.setattr("data_store.pipeline.time.sleep", sleeps.append)

    pipeline.backfill_market_data(conn, [], tracked, {}, None, date(2026, 1, 1), delay_seconds=5)

    assert fake_source.fetch_calls == []
    assert save_calls == []
    assert sleeps == []


def test_backfill_without_earliest_date_fetches_tickers_with_no_rows(monkeypatch):
    conn = object()
    fake_source = FakeSingleMarketDataSource()
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda conn, source, tickers: {})
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.backfill_market_data(conn, [], tracked, {}, None, date(2026, 1, 1), delay_seconds=0)

    assert fake_source.fetch_calls == [("AAPL", pipeline.UNBOUNDED_EARLIEST_DATE, date(2026, 1, 1))]


def test_backfill_with_explicit_earliest_date_still_fills_the_gap(monkeypatch):
    # The escape hatch: an explicit date means "reach further back than last time", so a ticker
    # with rows is not skipped -- it gets the stretch below its floor.
    conn = object()
    fake_source = FakeSingleMarketDataSource()
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(
        pipeline,
        "get_earliest_dates",
        lambda conn, source, tickers: {"AAPL": date(2010, 1, 1)},
    )
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    pipeline.backfill_market_data(
        conn, [], tracked, {}, date(1970, 1, 1), date(2026, 1, 1), delay_seconds=0
    )

    assert fake_source.fetch_calls == [("AAPL", date(1970, 1, 1), date(2010, 1, 1))]


def _run_backfill(monkeypatch, source, tracked, *, floors, **kwargs):
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: source)
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda c, s, t: floors)
    monkeypatch.setattr(pipeline, "save_raw_market_data", lambda c, s, a, df: len(df))
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)
    return pipeline.backfill_market_data(
        object(),
        [],
        tracked,
        {},
        kwargs.pop("earliest_date", None),
        date(2026, 1, 1),
        delay_seconds=0,
        **kwargs,
    )


def test_backfill_force_refresh_rewrites_a_ticker_that_already_has_data(monkeypatch):
    # Without this there is no supported way to repair a ticker left on two price scales --
    # plain backfill only ever extends *below* the earliest stored date.
    source = FakeSingleMarketDataSource()
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    result = _run_backfill(
        monkeypatch,
        source,
        tracked,
        floors={"AAPL": date(1980, 12, 12)},
        force_refresh=True,
    )

    assert source.fetch_calls == [("AAPL", pipeline.UNBOUNDED_EARLIEST_DATE, date(2026, 1, 1))]
    assert result["tickers_skipped"] == 0


def test_backfill_without_force_refresh_still_skips_a_ticker_that_has_data(monkeypatch):
    # The property that makes a plain rerun cheap must survive the new flag.
    source = FakeSingleMarketDataSource()
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    result = _run_backfill(monkeypatch, source, tracked, floors={"AAPL": date(1980, 12, 12)})

    assert source.fetch_calls == []
    assert result["tickers_skipped"] == 1


def test_backfill_force_refresh_honours_an_explicit_earliest_date(monkeypatch):
    source = FakeSingleMarketDataSource()
    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]

    _run_backfill(
        monkeypatch,
        source,
        tracked,
        floors={"AAPL": date(2000, 1, 1)},
        earliest_date=date(1990, 1, 1),
        force_refresh=True,
    )

    # Whole range rewritten, not just the gap below the floor.
    assert source.fetch_calls == [("AAPL", date(1990, 1, 1), date(2026, 1, 1))]


def test_backfill_window_force_refresh_never_skips():
    assert pipeline._backfill_window(
        date(2000, 1, 1), None, date(2026, 1, 1), force_refresh=True
    ) == (pipeline.UNBOUNDED_EARLIEST_DATE, date(2026, 1, 1))


def test_backfill_result_separates_skipped_fetched_and_failed(monkeypatch):
    fake_source = FakeSingleMarketDataSource(fail_tickers={"BAD"})
    monkeypatch.setitem(pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: fake_source)
    monkeypatch.setattr(
        pipeline,
        "get_earliest_dates",
        # DONE already has history, so it is skipped rather than fetched.
        lambda conn, source, tickers: {"DONE": date(2020, 1, 1)},
    )
    monkeypatch.setattr(
        pipeline, "save_raw_market_data", lambda conn, source, asset_type, df: len(df)
    )
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    result = pipeline.backfill_market_data(
        object(),
        [],
        [
            make_tracked_ticker(ticker="NEW", asset_type="equity"),
            make_tracked_ticker(ticker="DONE", asset_type="equity"),
            make_tracked_ticker(ticker="BAD", asset_type="equity"),
        ],
        {},
        None,
        date(2026, 1, 1),
        delay_seconds=0,
    )

    assert result["status"] == "partial"  # BAD failed
    assert result["tickers_resolved"] == 3
    assert result["tickers_fetched"] == 1
    assert result["tickers_skipped"] == 1
    assert result["tickers_failed"] == 1
    assert result["rows_saved"] == 1


def test_backfill_result_reports_nothing_to_do(monkeypatch):
    result = pipeline.backfill_market_data(
        object(), [], [], {}, None, date(2026, 1, 1), delay_seconds=0
    )

    assert result["status"] == "nothing_to_do"
    assert result["tickers_resolved"] == 0
    assert result["rows_saved"] == 0


@pytest.mark.parametrize("flow", ["ingest_market_data", "backfill_market_data"])
def test_every_flow_result_survives_a_process_boundary(monkeypatch, flow):
    # Stage 4 hands this back from a separate interpreter as an Airflow XCom, pickled there and
    # unpickled in Airflow's own environment where `data_store` is not importable. Anything
    # richer than plain builtins -- a dataclass, an enum, a date, a numpy int -- would fail to
    # unpickle there with ModuleNotFoundError. Keep the contract boring on purpose.
    monkeypatch.setattr(pipeline, "get_earliest_dates", lambda conn, source, tickers: {})
    monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)

    tracked = [make_tracked_ticker(ticker="AAPL", asset_type="equity")]
    args = (object(), [], tracked, {})
    if flow == "ingest_market_data":
        _patch_market_data_source(monkeypatch, FakeMarketDataSource(), [])
        result = pipeline.ingest_market_data(*args, date(2026, 1, 1), date(2026, 1, 10))
    else:
        monkeypatch.setitem(
            pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: FakeSingleMarketDataSource()
        )
        monkeypatch.setattr(pipeline, "save_raw_market_data", lambda conn, source, at, df: len(df))
        result = pipeline.backfill_market_data(*args, None, date(2026, 1, 1), delay_seconds=0)

    assert isinstance(result, dict)
    for key, value in result.items():
        assert type(key) is str, f"{key!r} is not a plain str"
        assert type(value) in (int, str), f"{key}={value!r} is {type(value).__name__}"
    assert pickle.loads(pickle.dumps(result)) == result
    # The keys every flow guarantees, so a caller can check any of them uniformly.
    assert {"status", "tickers_resolved", "rows_saved"} <= result.keys()


# --- ticker resolution: which holdings _resolve_priceable_tickers prices -------------------


def test_resolve_skips_placeholder_dash_tickers(monkeypatch):
    # iShares uses "-" for lines with no real symbol. It survives the emptiness guard, and if
    # its exchange happens to be mapped it becomes a bogus request like "-.L".
    monkeypatch.setattr(
        pipeline,
        "get_latest_tickers",
        lambda conn, fund_key: [("-", "London Stock Exchange"), ("HSBA", "London Stock Exchange")],
    )

    resolved = pipeline._resolve_priceable_tickers(
        object(), [make_fund()], [], {"London Stock Exchange": ".L"}
    )

    assert set(resolved) == {"HSBA.L"}
