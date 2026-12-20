from pathlib import Path

import pytest
from data_store.config_loader import load_macro_series
from data_store.macro.series import (
    SOURCE_REPORTED,
    YOY_PCT_CHANGE,
    SeriesTreatment,
    build_series_treatments,
    served_unit,
)


def test_every_example_series_has_the_declared_treatment():
    catalogue = load_macro_series(
        Path(__file__).resolve().parents[3] / "config/macro_series.yaml.example"
    )
    treatments = build_series_treatments(catalogue)
    expected = {
        ("fred", "CPIAUCSL"): SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
        ("fred", "GDPC1"): SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
        ("fred", "CPILFESL"): SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
        ("fred", "PCEPILFE"): SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
        ("fred", "INDPRO"): SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
        ("fred", "UNRATE"): SeriesTreatment("level_pct", SOURCE_REPORTED),
        ("fred", "PAYEMS"): SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
        ("eurostat", "prc_hicp_manr"): SeriesTreatment("yoy_pct", SOURCE_REPORTED),
        ("eurostat", "namq_10_gdp"): SeriesTreatment("yoy_pct", SOURCE_REPORTED),
    }
    assert treatments == expected


@pytest.mark.parametrize("measure", ["yoy_pct", "level_pct"])
def test_a_percentage_measure_is_served_in_percent_whatever_the_raw_unit(measure):
    assert served_unit(measure, "Index 1982-1984=100, not seasonally adjusted") == "percent"


def test_an_index_is_served_in_the_sources_own_unit():
    assert served_unit("index", "Index 2010=100") == "Index 2010=100"
