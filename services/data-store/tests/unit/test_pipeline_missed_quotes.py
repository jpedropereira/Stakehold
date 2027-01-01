"""Tickers and currency pairs the provider didn't answer for: counted, named, never `ok`.

Before IQ-7 the daily ingest couldn't tell them from ones with no data. In six December 2026 runs
every ETF and ETC was missed and the run still said `ok`.
"""

import logging
from datetime import date

import pandas as pd
import pytest
from data_store import pipeline
from data_store.config_loader import (
    CurrenciesConfig,
    CurrencyConfig,
    FundConfig,
    TickerConfig,
)

START = date(2026, 12, 16)
END = date(2026, 12, 23)
LIMIT = date(2025, 12, 23)


class Source:
    """Stands in for either yfinance source; `missed` maps a key to how it went wrong."""

    name = "yfinance"

    def __init__(self, missed=None, *, no_data=()):
        self.missed = missed or {}
        self.no_data = set(no_data)
        self.unreachable = set()
        self.errored = set()
        self.wait_budget_seconds = 0.0
        self.fetches = []
        self.budgets = []

    def fetch(self, keys, start_date, end_date):
        self.fetches.append((list(keys), start_date))
        self.budgets.append(self.wait_budget_seconds)
        self.unreachable = {k for k in keys if self.missed.get(k) == "unreachable"}
        self.errored = {k for k in keys if self.missed.get(k) == "errored"}
        kept = [k for k in keys if k not in self.missed and k not in self.no_data]
        if kept and isinstance(kept[0], tuple):
            return pd.DataFrame(kept, columns=["base_currency", "quote_currency"])
        return pd.DataFrame({"ticker": kept, "price_date": [start_date] * len(kept)})


def tracked(*tickers, asset_type="etf"):
    return [TickerConfig(t, t, asset_type, "yfinance", True) for t in tickers]


@pytest.fixture
def ingest(monkeypatch):
    saved = []

    def run(source, tickers, *, latest=None, holdings=()):
        instances = []
        monkeypatch.setitem(
            pipeline.MARKET_DATA_SOURCES, "yfinance", lambda: instances.append(source) or source
        )
        monkeypatch.setattr(
            pipeline,
            "save_raw_market_data",
            lambda c, s, a, df: saved.extend(df["ticker"]) or len(df),
        )
        latest = latest or {}
        monkeypatch.setattr(
            pipeline,
            "get_latest_close_dates",
            lambda c, s, asked: {t: latest.get(t, END) for t in asked if latest.get(t, END)},
        )
        monkeypatch.setattr(
            pipeline, "get_latest_tickers", lambda c, f: [(t, "NASDAQ") for t in holdings]
        )
        fund = FundConfig(
            key="fund",
            display_name="Fund",
            isin=None,
            provider="ishares",
            url="https://example.com",
            ticker="FUND.AS",
            price_source="yfinance",
            enabled=True,
        )
        result = pipeline.ingest_market_data(
            object(),
            [fund] if holdings else [],
            tickers,
            {"NASDAQ": None},
            START,
            END,
            catch_up_limit=LIMIT,
        )
        return result, instances

    run.saved = saved
    return run


def test_a_missed_ticker_makes_the_run_partial_and_the_priced_one_is_still_saved(ingest, caplog):
    caplog.set_level(logging.WARNING)

    result, _ = ingest(Source({"MISSED.AS": "unreachable"}), tracked("GOOD.AS", "MISSED.AS"))

    assert ingest.saved == ["GOOD.AS"]
    assert result["status"] == "partial"
    assert result["rows_saved"] == 1
    assert result["tickers_unreachable"] == 1
    assert result["tickers_errored"] == 0
    assert result["tickers_no_data"] == 0
    assert "MISSED.AS" in caplog.text
    assert "GOOD.AS" not in caplog.text
    assert "ingest-market-data --ticker" in caplog.text


def test_an_unexpected_error_is_counted_apart_and_also_makes_the_run_partial(ingest, caplog):
    caplog.set_level(logging.WARNING)

    result, _ = ingest(Source({"ODD.AS": "errored"}), tracked("GOOD.AS", "ODD.AS"))

    assert result["status"] == "partial"
    assert result["tickers_errored"] == 1
    assert result["tickers_unreachable"] == 0
    assert "ODD.AS" in caplog.text


def test_a_ticker_with_no_prices_is_counted_but_is_not_a_failure(ingest, caplog):
    # A holiday or a delisted holding. Some are always missing, so failing for them would make
    # every run red.
    caplog.set_level(logging.WARNING)

    result, _ = ingest(Source(no_data={"QUIET.AS"}), tracked("GOOD.AS", "QUIET.AS"))

    assert result["status"] == "ok"
    assert result["tickers_no_data"] == 1
    assert caplog.text == ""


def test_a_run_that_missed_everything_differs_from_one_with_no_prices_anywhere(ingest):
    missed, _ = ingest(Source({"A.AS": "unreachable"}), tracked("A.AS"))
    quiet, _ = ingest(Source(no_data={"A.AS"}), tracked("A.AS"))

    assert (missed["status"], missed["rows_saved"]) == ("partial", 0)
    assert (quiet["status"], quiet["rows_saved"]) == ("ok", 0)


def test_misses_are_added_up_over_every_window_and_group(ingest):
    source = Source({"OLD.AS": "unreachable", "NOW.AS": "unreachable", "COIN": "unreachable"})

    result, _ = ingest(
        source,
        tracked("OLD.AS", "NOW.AS", "GOOD.AS") + tracked("COIN", asset_type="crypto"),
        latest={"OLD.AS": date(2026, 12, 1)},
    )

    assert len(source.fetches) == 3
    assert result["tickers_unreachable"] == 3
    assert result["rows_saved"] == 1


def test_a_long_list_of_missed_tickers_is_shortened_with_its_full_count(ingest, caplog):
    caplog.set_level(logging.WARNING)
    names = [f"T{i:03d}" for i in range(50)]

    ingest(Source(dict.fromkeys(names, "unreachable")), tracked(*names))

    message = next(r.getMessage() for r in caplog.records if "T000" in r.getMessage())
    assert "50" in message
    assert "T019" in message
    assert "T020" not in message


def test_tracked_tickers_come_first_then_daily_rows_then_full_histories(ingest):
    source = Source()

    ingest(
        source,
        tracked("HELD", asset_type="equity") + tracked("ETF.AS"),
        holdings=["NEW", "HELD", "STOCK", "LATE"],
        latest={"NEW": None, "LATE": date(2026, 12, 1)},
    )

    assert source.fetches == [
        (["HELD"], START),
        (["ETF.AS"], START),
        (["STOCK"], START),
        (["LATE"], date(2026, 12, 1)),
        (["NEW"], pipeline.UNBOUNDED_EARLIEST_DATE),
    ]


def test_one_source_and_its_waiting_allowance_serve_the_whole_run(ingest):
    source = Source()

    _, instances = ingest(source, tracked("A.AS") + tracked("B", asset_type="crypto"))

    assert len(instances) == 1
    assert source.budgets == [pipeline.RATE_LIMIT_WAIT_BUDGET_SECONDS] * 2


# --- FX -----------------------------------------------------------------------------------------

USD, GBP = ("EUR", "USD"), ("EUR", "GBP")


def _currencies():
    return CurrenciesConfig(
        base_currency="EUR",
        currencies=[CurrencyConfig(code=c, enabled=True) for c in ("EUR", "USD", "GBP")],
    )


@pytest.fixture
def fx(monkeypatch):
    def use(source):
        monkeypatch.setitem(pipeline.FX_RATE_SOURCES, "yfinance", lambda: source)
        monkeypatch.setattr(pipeline, "save_fx_rates", lambda c, s, df: len(df))
        monkeypatch.setattr(pipeline, "get_earliest_fx_dates", lambda c, s, p: {})
        monkeypatch.setattr("data_store.pipeline.time.sleep", lambda s: None)
        return source

    return use


@pytest.mark.parametrize("how", ["unreachable", "errored"])
def test_one_missed_currency_pair_makes_the_fx_ingest_partial_and_is_named(fx, caplog, how):
    caplog.set_level(logging.WARNING)
    source = fx(Source({GBP: how}))

    result = pipeline.ingest_fx_rates(object(), _currencies(), START, END)

    assert result["status"] == "partial"
    assert result["rows_saved"] == 1
    assert result[f"currencies_{how}"] == 1
    assert "EUR/GBP" in caplog.text
    assert "EUR/USD" not in caplog.text
    assert source.budgets == [pipeline.RATE_LIMIT_WAIT_BUDGET_SECONDS]


def test_an_fx_ingest_that_missed_every_pair_is_never_ok(fx, caplog):
    caplog.set_level(logging.WARNING)
    fx(Source({USD: "unreachable", GBP: "unreachable"}))

    result = pipeline.ingest_fx_rates(object(), _currencies(), START, END)

    assert (result["status"], result["rows_saved"]) == ("partial", 0)
    assert result["currencies_unreachable"] == 2
    assert "EUR/USD" in caplog.text
    assert "EUR/GBP" in caplog.text


def test_an_fx_backfill_counts_a_missed_pair_as_failed(fx, caplog):
    caplog.set_level(logging.WARNING)
    source = fx(Source({USD: "unreachable", GBP: "errored"}))

    result = pipeline.backfill_fx_rates(object(), _currencies(), None, END, delay_seconds=0)

    assert result["status"] == "partial"
    assert result["currencies_failed"] == 2
    assert result["currencies_unreachable"] == 1
    assert result["currencies_fetched"] == 0
    assert "EUR/USD" in caplog.text
    # A backfill may be onboarding's, which must not be held up for minutes by one blocked key.
    assert set(source.budgets) == {0.0}
