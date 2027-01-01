import logging
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
from data_store.config_loader import load_macro_series
from data_store.macro.repository import SavedRates, SavedRawIndicators
from data_store.pipeline import (
    MACRO_INDICATOR_SOURCES,
    calculate_macro_indicator_rates,
    ingest_macro_indicators,
)

FRED_API_KEY = "key"  # pragma: allowlist secret


def catalogue(eu_regions=("EA",)):
    specs = load_macro_series(
        Path(__file__).resolve().parents[2] / "config/macro_series.yaml.example"
    )
    return [s for s in specs if s.source == "fred" and s.frequency != "daily"] + [
        replace(
            s, region=region, filters=dict(s.filters, geo=[region if region != "EA" else "EA21"])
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
        if self._df.empty:
            return self._df
        return pd.concat(
            [
                self._df.assign(indicator_code=spec.indicator_code, region=spec.region)
                for spec in series
            ],
            ignore_index=True,
        )


def fake_save_raw(conn, data):
    return SavedRawIndicators(
        rows=len(data),
        series=set(zip(data["source"], data["indicator_code"], data["region"], strict=True)),
    )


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
        patch(
            "data_store.pipeline.save_raw_macro_indicators", side_effect=fake_save_raw
        ) as mock_save,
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
            side_effect=lambda conn, df: saved_frames.append(df) or fake_save_raw(conn, df),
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
        patch("data_store.pipeline.save_raw_macro_indicators", side_effect=fake_save_raw),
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
        patch(
            "data_store.pipeline.save_raw_macro_indicators", side_effect=fake_save_raw
        ) as mock_save,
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

    def failing_save(conn, data):
        if data["source"].iloc[0] == "fred":
            raise RuntimeError("db is down")
        return fake_save_raw(conn, data)

    with (
        patch(
            "data_store.pipeline.MACRO_INDICATOR_SOURCES",
            {"fred": lambda **_: fred, "eurostat": lambda **_: eurostat},
        ),
        patch(
            "data_store.pipeline.save_raw_macro_indicators",
            side_effect=failing_save,
        ),
    ):
        result = ingest_macro_indicators(conn, fred_api_key=FRED_API_KEY, series=catalogue())

    assert result["status"] == "partial"
    assert result["sources_failed"] == 1
    assert result["rows_saved"] == 6  # all six enabled Eurostat series still landed


def test_ingest_macro_indicators_returns_ok_status_with_saved_row_counts():
    fred = FakeSource("fred", df=make_raw_df(rows=2))
    eurostat = FakeSource("eurostat", df=make_raw_df(rows=3))
    conn = MagicMock()

    with (
        patch(
            "data_store.pipeline.MACRO_INDICATOR_SOURCES",
            {"fred": lambda **_: fred, "eurostat": lambda **_: eurostat},
        ),
        patch("data_store.pipeline.save_raw_macro_indicators", side_effect=fake_save_raw),
    ):
        result = ingest_macro_indicators(conn, fred_api_key=FRED_API_KEY, series=catalogue())

    assert result["status"] == "ok"
    assert result["rows_saved"] == 32  # 7 FRED series x 2 rows + 6 Eurostat series x 3 rows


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
    assert result["status"] == "partial"
    assert result["series_failed"] == len([s for s in catalogue() if s.enabled])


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
    by_code = {s.indicator_code: s for s in catalogue()}
    specs = [by_code["prc_hicp_minr"], by_code["prc_hicp_minr_core"]]

    def fake_dataset(code, *, flags, filter_pars):
        assert code == "prc_hicp_minr"
        coicop = filter_pars["coicop18"][0]
        return pd.DataFrame(
            [
                {
                    "geo\\TIME_PERIOD": "EA21",
                    "unit": "RCH_A",
                    "coicop18": coicop,
                    "2024-01": 2.8 if coicop == "TOTAL" else 3.1,
                }
            ]
        )

    monkeypatch.setattr("data_store.macro.eurostat_source.eurostat.get_data_df", fake_dataset)
    conn = MagicMock()
    with patch(
        "data_store.pipeline.save_raw_macro_indicators", side_effect=fake_save_raw
    ) as save_raw:
        ingest = ingest_macro_indicators(conn, fred_api_key=None, series=specs)
    assert ingest["rows_saved"] == 2
    raw = save_raw.call_args.args[1]
    expected = {
        ("eurostat", "prc_hicp_minr", "EA"): 2.8,
        ("eurostat", "prc_hicp_minr_core", "EA"): 3.1,
    }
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


def test_missing_fred_series_is_reported_as_partial(monkeypatch, caplog):
    specs = [s for s in catalogue() if s.source == "fred"]
    specs = [replace(s, source_code="PAYEM") if s.indicator_code == "PAYEMS" else s for s in specs]

    class FakeFred:
        def __init__(self, *, api_key):
            pass

        def get_series(self, code):
            if code == "PAYEM":
                raise ValueError("No data exists")
            return pd.Series([42.0], index=pd.to_datetime(["2024-01-01"]))

    monkeypatch.setattr("data_store.macro.fred_source.Fred", FakeFred)
    with patch("data_store.pipeline.save_raw_macro_indicators", side_effect=fake_save_raw):
        result = ingest_macro_indicators(MagicMock(), fred_api_key=FRED_API_KEY, series=specs)

    assert result["status"] == "partial"
    assert result["rows_saved"] == 6
    assert result["series_total"] == 7
    assert result["series_failed"] == 1
    assert result["sources_failed"] == 1
    assert "PAYEMS" in caplog.text
    assert "US" in caplog.text


def test_missing_one_region_is_reported_as_partial(caplog):
    specs = [s for s in catalogue(["EA", "DE"]) if s.indicator_code == "prc_hicp_minr"]

    def fake_fetch(entries):
        return pd.DataFrame([{"indicator_code": "prc_hicp_minr", "region": "EA", "value": 2.8}])

    eurostat = MagicMock()
    eurostat.fetch.side_effect = fake_fetch
    with (
        patch("data_store.pipeline.MACRO_INDICATOR_SOURCES", {"eurostat": lambda: eurostat}),
        patch("data_store.pipeline.save_raw_macro_indicators", side_effect=fake_save_raw),
    ):
        result = ingest_macro_indicators(MagicMock(), fred_api_key=None, series=specs)

    assert result["status"] == "partial"
    assert result["series_failed"] == 1
    assert result["series_total"] == 2
    assert "DE" in caplog.text


def test_disabled_series_are_not_ingested_but_keep_their_rates():
    specs = [
        s if s.source == "fred" else replace(s, enabled=False)
        for s in catalogue()
        if s.indicator_code in {"UNRATE", "prc_hicp_manr"}
    ]
    fred = FakeSource("fred", df=make_raw_df())
    with (
        patch("data_store.pipeline.MACRO_INDICATOR_SOURCES", {"fred": lambda **_: fred}),
        patch("data_store.pipeline.save_raw_macro_indicators", side_effect=fake_save_raw),
    ):
        ingest = ingest_macro_indicators(MagicMock(), fred_api_key=FRED_API_KEY, series=specs)
    assert ingest["status"] == "ok"
    assert ingest["series_total"] == 1
    assert ingest["series_failed"] == 0

    raw = pd.DataFrame(
        [
            ["fred", "UNRATE", "US", "2024-01-01", "labour", "monthly", 4.2, "Percent"],
            ["eurostat", "prc_hicp_manr", "EA", "2024-01-01", "inflation", "monthly", 2.8, "Rate"],
        ],
        columns=RAW_COLUMNS,
    )
    with (
        patch("data_store.pipeline.get_raw_indicators", return_value=raw),
        patch(
            "data_store.pipeline.save_macro_indicator_rates", return_value=SavedRates(2, 2)
        ) as saved,
    ):
        rates = calculate_macro_indicator_rates(MagicMock(), series=specs)
    assert rates["status"] == "ok"
    assert rates["series_without_rates"] == 0
    assert set(saved.call_args.args[1]["indicator_code"]) == {"UNRATE", "prc_hicp_manr"}


def test_all_disabled_series_produce_nothing_to_do(caplog):
    specs = [replace(s, enabled=False) for s in catalogue()]
    with patch("data_store.pipeline.MACRO_INDICATOR_SOURCES", {}):
        result = ingest_macro_indicators(MagicMock(), fred_api_key=None, series=specs)
    assert result["status"] == "nothing_to_do"
    assert result["series_total"] == 0
    assert result["series_failed"] == 0
    assert "nothing to do" in caplog.text


def test_series_with_every_raw_row_rejected_is_reported_as_partial(caplog):
    specs = [s for s in catalogue() if s.indicator_code in {"UNRATE", "PAYEMS"}]
    fred = FakeSource("fred", df=make_raw_df())
    # Both series returned data, but the repository rejected all payroll observations.
    written = SavedRawIndicators(1, {("fred", "UNRATE", "US")})
    with (
        patch("data_store.pipeline.MACRO_INDICATOR_SOURCES", {"fred": lambda **_: fred}),
        patch("data_store.pipeline.save_raw_macro_indicators", return_value=written),
    ):
        result = ingest_macro_indicators(MagicMock(), fred_api_key=FRED_API_KEY, series=specs)

    assert result["rows_saved"] == 1
    assert result["status"] == "partial"
    assert result["series_failed"] == 1
    assert "PAYEMS" in caplog.text


@pytest.mark.parametrize(
    "indicator_code,indicator_type,measure,value",
    [
        ("prc_hicp_minr_core", "inflation", "yoy_pct", 2.4),
        ("sts_inpr_m", "growth", "yoy_pct", -0.2),
        ("une_rt_m", "labour", "level_pct", 6.6),
        ("ei_bssi_m_r2", "sentiment", "index", 95.8),
    ],
)
def test_euro_area_series_rates_are_the_reported_values(
    indicator_code, indicator_type, measure, value
):
    """Eurostat already reports each of these as the figure to show: a year-over-year rate, the
    unemployment rate, or the sentiment index. Its rate is the stored value, unchanged."""
    raw = pd.DataFrame(
        [
            ["eurostat", indicator_code, "EA", date, indicator_type, "monthly", value, "u"]
            for date in ("2024-01-01", "2025-01-01")
        ],
        columns=RAW_COLUMNS,
    )
    with (
        patch("data_store.pipeline.get_raw_indicators", return_value=raw),
        patch(
            "data_store.pipeline.save_macro_indicator_rates", return_value=SavedRates(2, 1)
        ) as save_rates,
    ):
        result = calculate_macro_indicator_rates(MagicMock(), series=catalogue())

    assert result["status"] == "ok"
    rates = save_rates.call_args.args[1]
    assert list(rates["rate_value"]) == [value, value]
    assert set(rates["measure"]) == {measure}
    assert set(rates["calculation_method"]) == {"source_reported"}


def test_daily_ingest_counts_a_missing_ecb_yield_without_losing_other_series(monkeypatch):
    specs = load_macro_series(Path(__file__).parents[2] / "config/macro_series.yaml.example")
    daily = [s for s in specs if s.frequency == "daily"]

    def fetch(self, key):
        if key.endswith("SR_2Y"):
            return None
        return pd.DataFrame(
            {"observation_date": [pd.Timestamp("2024-01-02").date()], "value": [1.5]}
        )

    monkeypatch.setattr("data_store.ecb.EcbClient.fetch", fetch)
    fred = FakeSource("fred", df=make_raw_df())
    monkeypatch.setitem(MACRO_INDICATOR_SOURCES, "fred", lambda **_: fred)
    with patch("data_store.pipeline.save_raw_macro_indicators", side_effect=fake_save_raw):
        result = ingest_macro_indicators(MagicMock(), fred_api_key=FRED_API_KEY, series=daily)
    assert result["status"] == "partial"
    assert result["series_failed"] == 1
    assert result["rows_saved"] == 7
