"""macro_view: the /macro page's growth and inflation charts (MC-3) and its snapshot tiles (MC-7),
built from what data-store returned for each series, a series or the error its call raised."""

from datetime import date
from decimal import Decimal

from web.datastore_client.base import MacroPoint, MacroSeries
from web.datastore_client.errors import (
    DataStoreNotConfigured,
    DataStoreUnavailable,
    MacroSeriesNotFound,
)
from web.macro_view import (
    EA_CORE_HICP,
    EA_GDP,
    EA_HICP,
    EA_UNEMPLOYMENT,
    INFLATION_TARGET,
    SERIES_KEYS,
    US_CORE_CPI,
    US_CPI,
    US_GDP,
    US_UNEMPLOYMENT,
    build_macro_page,
)


def _series(key, points, frequency="monthly"):
    return MacroSeries(
        source=key.source,
        code=key.code,
        region=key.region,
        category="inflation",
        measure="yoy_pct",
        frequency=frequency,
        unit="percent",
        first_date=points[0][0] if points else date(2000, 1, 1),
        last_date=points[-1][0] if points else date(2000, 1, 1),
        points=tuple(MacroPoint(d, Decimal(v)) for d, v in points),
    )


def _full():
    return {
        US_GDP: _series(
            US_GDP, [(date(2026, 4, 1), "2.0"), (date(2026, 7, 1), "2.4")], "quarterly"
        ),
        EA_GDP: _series(
            EA_GDP, [(date(2026, 4, 1), "1.1"), (date(2026, 7, 1), "1.3")], "quarterly"
        ),
        US_CPI: _series(US_CPI, [(date(2026, 9, 1), "2.9"), (date(2026, 10, 1), "3.1")]),
        EA_HICP: _series(EA_HICP, [(date(2026, 9, 1), "2.2"), (date(2026, 10, 1), "-0.4")]),
    }


def _chart(page, key):
    return next(chart for chart in page.charts if chart.key == key)


def test_the_series_are_the_eight_headline_ones_each_asked_for_once():
    """Euro-area inflation is prc_hicp_minr: Eurostat froze prc_hicp_manr at December 2025 when
    HICP moved to ECOICOP version 2, so the old series would stop the line there."""
    assert sorted((k.source, k.code, k.region) for k in SERIES_KEYS) == [
        ("eurostat", "namq_10_gdp", "EA"),
        ("eurostat", "prc_hicp_minr", "EA"),
        ("eurostat", "prc_hicp_minr_core", "EA"),
        ("eurostat", "une_rt_m", "EA"),
        ("fred", "CPIAUCSL", "US"),
        ("fred", "CPILFESL", "US"),
        ("fred", "GDPC1", "US"),
        ("fred", "UNRATE", "US"),
    ]


def test_growth_comes_before_inflation():
    page = build_macro_page(_full())

    assert [chart.key for chart in page.charts] == ["growth", "inflation"]
    assert page.not_configured is False


def test_a_chart_payload_has_dates_period_labels_and_one_line_per_region():
    growth = _chart(build_macro_page(_full()), "growth")

    assert growth.payload == {
        "dates": ["2026-04-01", "2026-07-01"],
        "periods": ["Q2 2026", "Q3 2026"],
        "series": [
            {"region": "US", "label": "US", "values": [2.0, 2.4]},
            {"region": "EA", "label": "Euro area", "values": [1.1, 1.3]},
        ],
        "target": None,
    }


def test_inflation_carries_the_two_percent_target_and_month_labels():
    inflation = _chart(build_macro_page(_full()), "inflation")

    assert INFLATION_TARGET == Decimal("2")
    assert inflation.payload["target"] == 2.0
    assert inflation.payload["periods"] == ["Sep 2026", "Oct 2026"]
    assert inflation.payload["series"][1]["values"] == [2.2, -0.4]


def test_dates_are_the_union_with_null_where_a_region_has_no_point():
    results = _full()
    results[EA_HICP] = _series(EA_HICP, [(date(2026, 8, 1), "2.0"), (date(2026, 9, 1), "2.2")])

    inflation = _chart(build_macro_page(results), "inflation")

    assert inflation.payload["dates"] == ["2026-08-01", "2026-09-01", "2026-10-01"]
    us, ea = inflation.payload["series"]
    assert us["values"] == [None, 2.9, 3.1]
    assert ea["values"] == [2.0, 2.2, None]


def test_the_summary_is_each_regions_latest_point_as_a_fraction():
    inflation = _chart(build_macro_page(_full()), "inflation")

    assert [(s.label, s.period, s.value) for s in inflation.summaries] == [
        ("US", "Oct 2026", Decimal("0.031")),
        ("Euro area", "Oct 2026", Decimal("-0.004")),
    ]
    assert inflation.notes == ()
    assert inflation.empty_reason is None


def test_a_region_that_failed_is_a_note_and_the_other_still_charts():
    results = _full()
    results[EA_GDP] = DataStoreUnavailable("timeout")

    growth = _chart(build_macro_page(results), "growth")

    assert [s["region"] for s in growth.payload["series"]] == ["US"]
    assert [s.label for s in growth.summaries] == ["US"]
    assert growth.notes == ("Euro-area growth couldn't be loaded.",)


def test_a_region_with_no_stored_series_reads_differently_from_a_failure():
    results = _full()
    results[US_CPI] = MacroSeriesNotFound("fred/CPIAUCSL/US")

    inflation = _chart(build_macro_page(results), "inflation")

    assert inflation.notes == ("No US inflation data yet.",)
    assert [s["region"] for s in inflation.payload["series"]] == ["EA"]


def test_an_empty_series_is_no_data_yet():
    results = _full()
    results[US_GDP] = _series(US_GDP, [], "quarterly")

    growth = _chart(build_macro_page(results), "growth")

    assert growth.notes == ("No US growth data yet.",)


def test_a_chart_with_no_region_data_has_no_payload_and_says_why():
    results = _full()
    results[US_GDP] = MacroSeriesNotFound("x")
    results[EA_GDP] = _series(EA_GDP, [], "quarterly")

    growth = _chart(build_macro_page(results), "growth")

    assert growth.payload is None
    assert growth.summaries == ()
    assert growth.empty_reason == "No growth data yet."
    assert growth.notes == ()


def test_a_chart_whose_every_call_failed_says_it_couldnt_be_loaded():
    results = _full()
    results[US_CPI] = DataStoreUnavailable("x")
    results[EA_HICP] = DataStoreUnavailable("x")

    inflation = _chart(build_macro_page(results), "inflation")

    assert inflation.payload is None
    assert inflation.empty_reason == "Inflation couldn't be loaded."
    assert inflation.notes == ()


def test_one_failure_and_one_empty_region_is_a_failure_with_both_notes():
    """A failure must never read as "no data yet", even when the other region has none."""
    results = _full()
    results[US_CPI] = DataStoreUnavailable("x")
    results[EA_HICP] = MacroSeriesNotFound("x")

    inflation = _chart(build_macro_page(results), "inflation")

    assert inflation.payload is None
    assert inflation.empty_reason == "Inflation couldn't be loaded."
    assert inflation.notes == (
        "US inflation couldn't be loaded.",
        "No euro-area inflation data yet.",
    )


def test_not_configured_is_a_page_state():
    page = build_macro_page({key: DataStoreNotConfigured("unset") for key in SERIES_KEYS})

    assert page.not_configured is True


def test_a_series_missing_from_the_results_counts_as_a_failure():
    results = _full()
    del results[US_CPI]

    inflation = _chart(build_macro_page(results), "inflation")

    assert inflation.notes == ("US inflation couldn't be loaded.",)


def test_each_chart_names_its_canvas_and_data_island():
    page = build_macro_page(_full())

    assert [(c.canvas_id, c.data_id) for c in page.charts] == [
        ("macro-growth-chart", "macro-growth-data"),
        ("macro-inflation-chart", "macro-inflation-data"),
    ]


# The snapshot tiles (MC-7).


def _tiles(page, region):
    group = next(group for group in page.snapshot if group.label == region)
    return {tile.label: tile for tile in group.tiles}


def test_the_snapshot_has_the_same_four_tiles_for_each_region():
    page = build_macro_page(_full())

    assert [(g.label, [t.label for t in g.tiles]) for g in page.snapshot] == [
        ("US", ["Inflation", "Core inflation", "GDP growth", "Unemployment"]),
        ("Euro area", ["Inflation", "Core inflation", "GDP growth", "Unemployment"]),
    ]


def test_each_tile_names_the_release_its_figure_comes_from():
    page = build_macro_page(_full())

    assert [t.release for t in _tiles(page, "US").values()] == [
        "CPI, BLS",
        "CPI, BLS",
        "GDP, BEA",
        "Employment Situation, BLS",
    ]
    assert [t.release for t in _tiles(page, "Euro area").values()] == [
        "HICP, Eurostat",
        "HICP, Eurostat",
        "GDP, Eurostat",
        "Unemployment, Eurostat",
    ]


def test_a_tile_has_the_latest_value_its_changes_direction_and_period():
    results = _full()
    results[US_CORE_CPI] = _series(
        US_CORE_CPI,
        [(date(2025, 11, 1), "2.6"), (date(2026, 8, 1), "2.4"), (date(2026, 11, 1), "2.9")],
    )

    tile = _tiles(build_macro_page(results), "US")["Core inflation"]

    assert tile.value == Decimal("0.029")
    assert tile.change_3m == Decimal("0.005")
    assert tile.change_12m == Decimal("0.003")
    assert tile.direction == "rising"
    assert tile.period == "Nov 2026"
    assert tile.empty_reason is None


def test_a_quarterly_tile_names_its_quarter():
    tile = _tiles(build_macro_page(_full()), "US")["GDP growth"]

    assert (tile.period, tile.change_3m, tile.direction) == ("Q3 2026", Decimal("0.004"), "rising")


def test_a_tile_with_too_little_history_keeps_its_value_without_a_direction():
    results = _full()
    results[EA_UNEMPLOYMENT] = _series(EA_UNEMPLOYMENT, [(date(2026, 10, 1), "6.6")])

    tile = _tiles(build_macro_page(results), "Euro area")["Unemployment"]

    assert tile.value == Decimal("0.066")
    assert (tile.change_3m, tile.change_12m, tile.direction) == (None, None, None)
    assert tile.empty_reason is None


def test_a_tile_with_no_data_reads_differently_from_one_that_failed():
    results = _full()
    results[US_CORE_CPI] = MacroSeriesNotFound("x")
    results[US_UNEMPLOYMENT] = _series(US_UNEMPLOYMENT, [])
    results[EA_CORE_HICP] = DataStoreUnavailable("x")

    page = build_macro_page(results)

    us, ea = _tiles(page, "US"), _tiles(page, "Euro area")
    assert us["Core inflation"].empty_reason == "No data yet."
    assert us["Unemployment"].empty_reason == "No data yet."
    assert ea["Core inflation"].empty_reason == "Couldn't be loaded."
    assert ea["Core inflation"].value is None
    assert us["Inflation"].value == Decimal("0.031")


def test_a_tile_whose_series_is_missing_from_the_results_counts_as_a_failure():
    """_full() has only the charts' four series."""
    tile = _tiles(build_macro_page(_full()), "US")["Unemployment"]

    assert tile.empty_reason == "Couldn't be loaded."


def test_not_configured_has_no_snapshot():
    page = build_macro_page({key: DataStoreNotConfigured("unset") for key in SERIES_KEYS})

    assert page.snapshot == ()
