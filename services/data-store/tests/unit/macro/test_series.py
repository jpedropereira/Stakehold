import pytest
from data_store.macro.eurostat_source import (
    EUROSTAT_DATASETS,
    EurostatMacroIndicatorSource,
)
from data_store.macro.fred_source import FRED_SERIES, FredMacroIndicatorSource
from data_store.macro.series import (
    SOURCE_REPORTED,
    YOY_PCT_CHANGE,
    SeriesTreatment,
    build_series_treatments,
    served_unit,
)


def test_builds_one_treatment_per_series_keyed_by_source_and_code():
    registries = {
        "fred": {
            "CPIAUCSL": {"measure": "yoy_pct", "calculation_method": "yoy_pct_change"},
            "UNRATE": {"measure": "level_pct", "calculation_method": "source_reported"},
        },
        "eurostat": {
            "prc_hicp_manr": {"measure": "yoy_pct", "calculation_method": "source_reported"},
        },
    }

    treatments = build_series_treatments(registries)

    assert treatments == {
        ("fred", "CPIAUCSL"): SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
        ("fred", "UNRATE"): SeriesTreatment("level_pct", SOURCE_REPORTED),
        ("eurostat", "prc_hicp_manr"): SeriesTreatment("yoy_pct", SOURCE_REPORTED),
    }


def test_an_unknown_measure_is_refused():
    registries = {
        "fred": {"X": {"measure": "yoy_percent", "calculation_method": "source_reported"}}
    }

    with pytest.raises(ValueError, match="yoy_percent"):
        build_series_treatments(registries)


def test_an_unknown_calculation_method_is_refused():
    registries = {"fred": {"X": {"measure": "yoy_pct", "calculation_method": "mom_change"}}}

    with pytest.raises(ValueError, match="mom_change"):
        build_series_treatments(registries)


def test_a_yoy_change_series_must_declare_a_yoy_measure():
    # Computing a year-over-year change from a level always yields a YoY percentage, so a
    # registry entry that says otherwise is a typo, not a choice.
    registries = {"fred": {"X": {"measure": "index", "calculation_method": "yoy_pct_change"}}}

    with pytest.raises(ValueError, match="X"):
        build_series_treatments(registries)


def test_a_series_missing_its_treatment_is_refused():
    registries = {"fred": {"X": {"frequency": "monthly"}}}

    with pytest.raises(ValueError, match="X"):
        build_series_treatments(registries)


def test_every_series_the_sources_fetch_today_has_a_treatment():
    treatments = build_series_treatments(
        {
            FredMacroIndicatorSource.name: FRED_SERIES,
            EurostatMacroIndicatorSource.name: EUROSTAT_DATASETS,
        }
    )

    assert set(treatments) == {("fred", code) for code in FRED_SERIES} | {
        ("eurostat", code) for code in EUROSTAT_DATASETS
    }
    assert treatments[("fred", "CPIAUCSL")] == SeriesTreatment("yoy_pct", YOY_PCT_CHANGE)
    assert treatments[("eurostat", "prc_hicp_manr")] == SeriesTreatment("yoy_pct", SOURCE_REPORTED)


@pytest.mark.parametrize("measure", ["yoy_pct", "level_pct"])
def test_a_percentage_measure_is_served_in_percent_whatever_the_raw_unit(measure):
    assert served_unit(measure, "Index 1982-1984=100, not seasonally adjusted") == "percent"


def test_an_index_is_served_in_the_sources_own_unit():
    assert served_unit("index", "Index 2010=100") == "Index 2010=100"
