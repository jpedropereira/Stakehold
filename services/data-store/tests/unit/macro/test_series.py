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
        ("eurostat", "prc_hicp_minr"): SeriesTreatment("yoy_pct", SOURCE_REPORTED),
        ("eurostat", "prc_hicp_minr_core"): SeriesTreatment("yoy_pct", SOURCE_REPORTED),
        ("eurostat", "namq_10_gdp"): SeriesTreatment("yoy_pct", SOURCE_REPORTED),
        ("eurostat", "sts_inpr_m"): SeriesTreatment("yoy_pct", SOURCE_REPORTED),
        ("eurostat", "une_rt_m"): SeriesTreatment("level_pct", SOURCE_REPORTED),
        ("eurostat", "ei_bssi_m_r2"): SeriesTreatment("index", SOURCE_REPORTED),
    }
    for provider, codes in [
        ("ecb", ["DFR", "AAA_2Y", "AAA_10Y"]),
        ("fred", ["DFF", "DGS2", "DGS10", "T5YIE", "T5YIFR"]),
    ]:
        for code in codes:
            expected[provider, code] = SeriesTreatment("level_pct", SOURCE_REPORTED)
    assert treatments == expected


def test_the_example_reads_euro_area_hicp_from_the_ecoicop2_dataset():
    """Eurostat froze prc_hicp_manr at December 2025 when HICP moved to ECOICOP version 2 and
    replaced it with prc_hicp_minr, whose all-items code is coicop18 TOTAL rather than coicop CP00.
    The old entry stays, disabled, so its stored history keeps its treatment."""
    catalogue = load_macro_series(
        Path(__file__).resolve().parents[3] / "config/macro_series.yaml.example"
    )
    by_code = {(s.source, s.indicator_code, s.region): s for s in catalogue}

    current = by_code[("eurostat", "prc_hicp_minr", "EA")]
    assert current.enabled is True
    assert current.source_code == "prc_hicp_minr"
    assert current.filters == {"geo": ["EA21"], "unit": ["RCH_A"], "coicop18": ["TOTAL"]}
    assert (current.indicator_type, current.frequency, current.measure) == (
        "inflation",
        "monthly",
        "yoy_pct",
    )

    frozen = by_code[("eurostat", "prc_hicp_manr", "EA")]
    assert frozen.enabled is False
    assert frozen.filters == {"geo": ["EA20"], "unit": ["RCH_A"], "coicop": ["CP00"]}


def test_every_enabled_euro_area_example_series_reads_ea21():
    """EA is our alias for Eurostat's EA21 aggregate (Bulgaria joined on 1 January 2026). Only the
    disabled prc_hicp_manr keeps EA20, the slice its stored history came from."""
    catalogue = load_macro_series(
        Path(__file__).resolve().parents[3] / "config/macro_series.yaml.example"
    )
    euro_area = [s for s in catalogue if s.source == "eurostat" and s.region == "EA"]
    assert {s.indicator_code: (s.enabled, s.filters["geo"]) for s in euro_area} == {
        "prc_hicp_minr": (True, ["EA21"]),
        "prc_hicp_minr_core": (True, ["EA21"]),
        "namq_10_gdp": (True, ["EA21"]),
        "sts_inpr_m": (True, ["EA21"]),
        "une_rt_m": (True, ["EA21"]),
        "ei_bssi_m_r2": (True, ["EA21"]),
        "prc_hicp_manr": (False, ["EA20"]),
    }


@pytest.mark.parametrize("measure", ["yoy_pct", "level_pct"])
def test_a_percentage_measure_is_served_in_percent_whatever_the_raw_unit(measure):
    assert served_unit(measure, "Index 1982-1984=100, not seasonally adjusted") == "percent"


def test_an_index_is_served_in_the_sources_own_unit():
    assert served_unit("index", "Index 2010=100") == "Index 2010=100"
