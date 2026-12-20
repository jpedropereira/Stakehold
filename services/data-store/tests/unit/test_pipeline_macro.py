import logging
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
from data_store.config_loader import load_macro_series
from data_store.macro.repository import SavedRates
from data_store.pipeline import calculate_macro_indicator_rates, ingest_macro_indicators

FRED_API_KEY = "key"  # pragma: allowlist secret


def catalogue(eu_regions=("EA",)):
    specs = load_macro_series(
        Path(__file__).resolve().parents[2] / "config/macro_series.yaml.example"
    )
    return [s for s in specs if s.source == "fred"] + [
        replace(
            s, region=region, filters=dict(s.filters, geo=[region if region != "EA" else "EA20"])
        )
        for region in eu_regions
        for s in specs
        if s.source == "eurostat"
    ]


class FakeSource:
    def __init__(self, name, df=None, error=None):
        self.name = name
        self._df = df if df is not None else pd.DataFrame()
        self._error = error
        self.calls = []

    def fetch(self, series):
        self.calls.append(list(dict.fromkeys(s.region for s in series)))
        if self._error is not None:
            raise self._error
        return self._df


def make_raw_df(rows=1):
    return pd.DataFrame(
        [["US", "2024-01-01", "inflation", "monthly", 300.1, "Index"]] * rows,
        columns=["region", "observation_date", "indicator_type", "frequency", "value", "unit"],
    )


@pytest.fixture(autouse=True)
def caplog_info(caplog):
    caplog.set_level(logging.INFO)


def test_ingest_macro_indicators_fetches_fred_as_us_and_eurostat_as_configured():
    fred = FakeSource("fred", df=make_raw_df())
    eurostat = FakeSource("eurostat", df=make_raw_df())
    conn = MagicMock()

    with (
        patch(
            "data_store.pipeline.MACRO_INDICATOR_SOURCES",
            {"fred": lambda **_: fred, "eurostat": lambda **_: eurostat},
        ),
        patch("data_store.pipeline.save_raw_macro_indicators", return_value=1) as mock_save,
    ):
        ingest_macro_indicators(conn, fred_api_key=FRED_API_KEY, series=catalogue(["EA", "DE"]))

    assert fred.calls == [["US"]]
    assert eurostat.calls == [["EA", "DE"]]
    assert mock_save.call_count == 2


def test_ingest_macro_indicators_stamps_each_sources_own_name():
    fred = FakeSource("fred", df=make_raw_df())
    eurostat = FakeSource("eurostat", df=make_raw_df())
    conn = MagicMock()
    saved_frames = []

    with (
        patch(
            "data_store.pipeline.MACRO_INDICATOR_SOURCES",
            {"fred": lambda **_: fred, "eurostat": lambda **_: eurostat},
        ),
        patch(
            "data_store.pipeline.save_raw_macro_indicators",
            side_effect=lambda conn, df: saved_frames.append(df) or len(df),
        ),
    ):
        ingest_macro_indicators(conn, fred_api_key=FRED_API_KEY, series=catalogue())

    sources_seen = {df["source"].iloc[0] for df in saved_frames}
    assert sources_seen == {"fred", "eurostat"}


def test_ingest_macro_indicators_skips_eurostat_when_no_eu_regions_configured():
    fred = FakeSource("fred", df=make_raw_df())
    eurostat = FakeSource("eurostat")
    conn = MagicMock()

    with (
        patch(
            "data_store.pipeline.MACRO_INDICATOR_SOURCES",
            {"fred": lambda **_: fred, "eurostat": lambda **_: eurostat},
        ),
        patch("data_store.pipeline.save_raw_macro_indicators", return_value=1),
    ):
        ingest_macro_indicators(conn, fred_api_key=FRED_API_KEY, series=catalogue([]))

    assert eurostat.calls == []
    assert fred.calls == [["US"]]


def test_ingest_macro_indicators_isolates_a_failing_source(caplog):
    fred = FakeSource("fred", error=RuntimeError("FRED is down"))
    eurostat = FakeSource("eurostat", df=make_raw_df())
    conn = MagicMock()

    with (
        patch(
            "data_store.pipeline.MACRO_INDICATOR_SOURCES",
            {"fred": lambda **_: fred, "eurostat": lambda **_: eurostat},
        ),
        patch("data_store.pipeline.save_raw_macro_indicators", return_value=1) as mock_save,
    ):
        result = ingest_macro_indicators(conn, fred_api_key=FRED_API_KEY, series=catalogue())

    assert mock_save.call_count == 1  # only eurostat's save happened
    assert result["status"] == "partial"
    assert result["sources_failed"] == 1
    assert "FRED is down" in caplog.text


def test_ingest_macro_indicators_isolates_a_failing_save():
    # A save failure for one source (a DB error, not a fetch error) must not cost the other
    # source's data -- save_raw_macro_indicators lives inside the same try/except as fetch()
    # specifically so this stays isolated too.
    fred = FakeSource("fred", df=make_raw_df())
    eurostat = FakeSource("eurostat", df=make_raw_df())
    conn = MagicMock()

    with (
        patch(
            "data_store.pipeline.MACRO_INDICATOR_SOURCES",
            {"fred": lambda **_: fred, "eurostat": lambda **_: eurostat},
        ),
        patch(
            "data_store.pipeline.save_raw_macro_indicators",
            side_effect=[RuntimeError("db is down"), 1],
        ),
    ):
        result = ingest_macro_indicators(conn, fred_api_key=FRED_API_KEY, series=catalogue())

    assert result["status"] == "partial"
    assert result["sources_failed"] == 1
    assert result["rows_saved"] == 1  # eurostat's save still landed


def test_ingest_macro_indicators_returns_ok_status_with_saved_row_counts():
    fred = FakeSource("fred", df=make_raw_df(rows=2))
    eurostat = FakeSource("eurostat", df=make_raw_df(rows=3))
    conn = MagicMock()

    with (
        patch(
            "data_store.pipeline.MACRO_INDICATOR_SOURCES",
            {"fred": lambda **_: fred, "eurostat": lambda **_: eurostat},
        ),
        patch("data_store.pipeline.save_raw_macro_indicators", side_effect=[2, 3]),
    ):
        result = ingest_macro_indicators(conn, fred_api_key=FRED_API_KEY, series=catalogue())

    assert result["status"] == "ok"
    assert result["rows_saved"] == 5


def test_ingest_macro_indicators_handles_empty_fetch_result_without_saving():
    fred = FakeSource("fred", df=pd.DataFrame())
    eurostat = FakeSource("eurostat", df=pd.DataFrame())
    conn = MagicMock()

    with (
        patch(
            "data_store.pipeline.MACRO_INDICATOR_SOURCES",
            {"fred": lambda **_: fred, "eurostat": lambda **_: eurostat},
        ),
        patch("data_store.pipeline.save_raw_macro_indicators") as mock_save,
    ):
        result = ingest_macro_indicators(conn, fred_api_key=FRED_API_KEY, series=catalogue())

    mock_save.assert_not_called()
    assert result["rows_saved"] == 0


def test_calculate_macro_indicator_rates_logs_nothing_to_do_on_empty_raw_table():
    conn = MagicMock()

    with patch("data_store.pipeline.get_raw_indicators", return_value=pd.DataFrame()):
        result = calculate_macro_indicator_rates(conn, series=catalogue())

    assert result["status"] == "nothing_to_do"
    assert result["rows_saved"] == 0


def test_calculate_macro_indicator_rates_computes_and_saves():
    conn = MagicMock()
    raw = pd.DataFrame(
        [["eurostat", "prc_hicp_manr", "EA", "2024-01-01", "inflation", "monthly", 2.8, "u"]],
        columns=[
            "source",
            "indicator_code",
            "region",
            "observation_date",
            "indicator_type",
            "frequency",
            "value",
            "unit",
        ],
    )

    with (
        patch("data_store.pipeline.get_raw_indicators", return_value=raw),
        patch(
            "data_store.pipeline.save_macro_indicator_rates", return_value=SavedRates(1, 1)
        ) as mock_save,
    ):
        result = calculate_macro_indicator_rates(conn, series=catalogue())

    assert result["status"] == "ok"
    assert result["rows_saved"] == 1
    assert result["series_without_rates"] == 0
    saved = mock_save.call_args.args[1]
    assert list(saved["indicator_code"]) == ["prc_hicp_manr"]
    assert list(saved["measure"]) == ["yoy_pct"]


RAW_COLUMNS = [
    "source",
    "indicator_code",
    "region",
    "observation_date",
    "indicator_type",
    "frequency",
    "value",
    "unit",
]


def test_calculate_macro_indicator_rates_reports_a_series_with_no_rates_as_failed(caplog):
    # A series in raw_macro_indicators that no source declares a treatment for gets no rates.
    # That is an anomaly to fix, so the run must not report itself as a clean success.
    conn = MagicMock()
    raw = pd.DataFrame(
        [
            ["eurostat", "prc_hicp_manr", "EA", "2024-01-01", "inflation", "monthly", 2.8, "u"],
            ["fred", "NOTDECLARED", "US", "2024-01-01", "growth", "monthly", 1.0, "u"],
        ],
        columns=RAW_COLUMNS,
    )

    with (
        patch("data_store.pipeline.get_raw_indicators", return_value=raw),
        patch("data_store.pipeline.save_macro_indicator_rates", return_value=SavedRates(1, 1)),
    ):
        result = calculate_macro_indicator_rates(conn, series=catalogue())

    assert result["status"] == "partial"
    assert result["series_without_rates"] == 1
    assert result["series_total"] == 2
    assert "1 of 2 series have no rates stored" in caplog.text


def test_calculate_macro_indicator_rates_reports_a_series_dropped_while_saving_as_failed(caplog):
    # Both series compute, but the repository stores only one (out-of-range values are dropped
    # there), so the count has to come from what was saved, not from what was computed.
    conn = MagicMock()
    raw = pd.DataFrame(
        [
            ["eurostat", "prc_hicp_manr", "EA", "2024-01-01", "inflation", "monthly", 2.8, "u"],
            ["eurostat", "prc_hicp_manr", "DE", "2024-01-01", "inflation", "monthly", 1e11, "u"],
        ],
        columns=RAW_COLUMNS,
    )

    with (
        patch("data_store.pipeline.get_raw_indicators", return_value=raw),
        patch("data_store.pipeline.save_macro_indicator_rates", return_value=SavedRates(1, 1)),
    ):
        result = calculate_macro_indicator_rates(conn, series=catalogue())

    assert result["status"] == "partial"
    assert result["rows_saved"] == 1
    assert result["series_without_rates"] == 1
    assert "1 of 2 series have no rates stored" in caplog.text


def test_same_eurostat_dataset_slices_reach_both_saves_as_distinct_series(monkeypatch):
    headline = next(s for s in catalogue() if s.indicator_code == "prc_hicp_manr")
    core = replace(
        headline,
        indicator_code="core_hicp",
        filters=dict(headline.filters, coicop=["TOT_X_NRG_FOOD"]),
    )
    specs = [headline, core]

    def fake_dataset(code, *, flags, filter_pars):
        assert code == "prc_hicp_manr"
        coicop = filter_pars["coicop"][0]
        return pd.DataFrame(
            [
                {
                    "geo\\TIME_PERIOD": "EA20",
                    "unit": "RCH_A",
                    "coicop": coicop,
                    "2024-01": 2.8 if coicop == "CP00" else 3.1,
                }
            ]
        )

    monkeypatch.setattr("data_store.macro.eurostat_source.eurostat.get_data_df", fake_dataset)
    conn = MagicMock()
    with patch("data_store.pipeline.save_raw_macro_indicators", return_value=2) as save_raw:
        ingest = ingest_macro_indicators(conn, fred_api_key=None, series=specs)
    assert ingest["rows_saved"] == 2
    raw = save_raw.call_args.args[1]
    expected = {("eurostat", "prc_hicp_manr", "EA"): 2.8, ("eurostat", "core_hicp", "EA"): 3.1}
    key_columns = ["source", "indicator_code", "region"]
    assert raw.set_index(key_columns)["value"].to_dict() == expected
    assert len(raw) == 2

    with (
        patch("data_store.pipeline.get_raw_indicators", return_value=raw),
        patch(
            "data_store.pipeline.save_macro_indicator_rates", return_value=SavedRates(2, 2)
        ) as save_rates,
    ):
        result = calculate_macro_indicator_rates(conn, series=specs)
    assert result["series_total"] == 2
    assert result["series_without_rates"] == 0
    rates = save_rates.call_args.args[1]
    assert rates.set_index(key_columns)["rate_value"].to_dict() == expected
    assert len(rates) == 2
