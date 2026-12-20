import logging

import pandas as pd
import pytest
from data_store.macro.calculator import (
    SOURCE_REPORTED,
    YOY_PCT_CHANGE,
    compute_indicator_rates,
)
from data_store.macro.series import SeriesTreatment

# The treatments the sources declare today, plus the pass-through shapes later series take.
TREATMENTS = {
    ("eurostat", "prc_hicp_manr"): SeriesTreatment("yoy_pct", SOURCE_REPORTED),
    ("eurostat", "namq_10_gdp"): SeriesTreatment("yoy_pct", SOURCE_REPORTED),
    ("fred", "CPIAUCSL"): SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
    ("fred", "CPILFESL"): SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
    ("fred", "GDPC1"): SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
    ("fred", "UNRATE"): SeriesTreatment("level_pct", SOURCE_REPORTED),
    ("fred", "XYZ"): SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
}


def make_raw(rows):
    return pd.DataFrame(
        rows,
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


def test_eurostat_rows_pass_through_as_source_reported():
    raw = make_raw(
        [
            ["eurostat", "prc_hicp_manr", "EA", "2024-01-01", "inflation", "monthly", 2.8, "u"],
            ["eurostat", "prc_hicp_manr", "EA", "2024-02-01", "inflation", "monthly", 2.6, "u"],
        ]
    )

    result = compute_indicator_rates(raw, TREATMENTS)

    assert list(result["rate_value"]) == [2.8, 2.6]
    assert (result["calculation_method"] == SOURCE_REPORTED).all()


def test_fred_monthly_series_computes_yoy_pct_change_with_a_twelve_row_lag():
    rows = [
        ["fred", "CPIAUCSL", "US", f"2023-{m:02d}-01", "inflation", "monthly", 100.0 + m, "idx"]
        for m in range(1, 13)
    ] + [["fred", "CPIAUCSL", "US", "2024-01-01", "inflation", "monthly", 121.0, "idx"]]
    raw = make_raw(rows)

    result = compute_indicator_rates(raw, TREATMENTS)

    # Only the 13th observation (2024-01) has a prior-year value (2023-01 = 101.0) to compare
    # against -- the first twelve rows of the series are dropped, not nulled.
    assert len(result) == 1
    row = result.iloc[0]
    assert row["observation_date"] == "2024-01-01"
    assert row["rate_value"] == pytest.approx((121.0 / 101.0 - 1) * 100)
    assert row["calculation_method"] == YOY_PCT_CHANGE


def test_fred_quarterly_series_computes_yoy_pct_change_with_a_four_row_lag():
    rows = [
        ["fred", "GDPC1", "US", "2023-01-01", "growth", "quarterly", 20000.0, "lvl"],
        ["fred", "GDPC1", "US", "2023-04-01", "growth", "quarterly", 20100.0, "lvl"],
        ["fred", "GDPC1", "US", "2023-07-01", "growth", "quarterly", 20200.0, "lvl"],
        ["fred", "GDPC1", "US", "2023-10-01", "growth", "quarterly", 20300.0, "lvl"],
        ["fred", "GDPC1", "US", "2024-01-01", "growth", "quarterly", 20600.0, "lvl"],
    ]
    raw = make_raw(rows)

    result = compute_indicator_rates(raw, TREATMENTS)

    assert len(result) == 1
    row = result.iloc[0]
    assert row["observation_date"] == "2024-01-01"
    assert row["rate_value"] == pytest.approx((20600.0 / 20000.0 - 1) * 100)


def test_series_in_different_regions_are_computed_independently():
    raw = make_raw(
        [
            ["eurostat", "prc_hicp_manr", "EA", "2024-01-01", "inflation", "monthly", 2.8, "u"],
            ["eurostat", "prc_hicp_manr", "DE", "2024-01-01", "inflation", "monthly", 3.1, "u"],
            ["eurostat", "namq_10_gdp", "EA", "2024-01-01", "growth", "quarterly", 0.7, "u"],
        ]
    )

    result = compute_indicator_rates(raw, TREATMENTS)

    assert len(result) == 3
    ea_inflation = result[(result["region"] == "EA") & (result["indicator_type"] == "inflation")]
    de_inflation = result[(result["region"] == "DE") & (result["indicator_type"] == "inflation")]
    assert ea_inflation["rate_value"].iloc[0] == 2.8
    assert de_inflation["rate_value"].iloc[0] == 3.1


def test_two_series_of_one_type_in_one_region_are_computed_independently():
    # Headline and core CPI are both US inflation: each keeps its own YoY computation and its
    # own indicator_code, rather than blending into one series or one being dropped.
    rows = []
    for code, base in (("CPIAUCSL", 100.0), ("CPILFESL", 200.0)):
        rows += [
            ["fred", code, "US", f"2023-{m:02d}-01", "inflation", "monthly", base + m, "idx"]
            for m in range(1, 13)
        ]
    rows += [
        ["fred", "CPIAUCSL", "US", "2024-01-01", "inflation", "monthly", 110.0, "idx"],
        ["fred", "CPILFESL", "US", "2024-01-01", "inflation", "monthly", 220.0, "idx"],
    ]
    raw = make_raw(rows)

    result = compute_indicator_rates(raw, TREATMENTS).set_index("indicator_code")

    assert sorted(result.index) == ["CPIAUCSL", "CPILFESL"]
    assert result.loc["CPIAUCSL", "rate_value"] == pytest.approx((110.0 / 101.0 - 1) * 100)
    assert result.loc["CPILFESL", "rate_value"] == pytest.approx((220.0 / 201.0 - 1) * 100)
    assert (result["indicator_type"] == "inflation").all()


def test_a_level_pct_series_passes_through_whatever_its_source():
    # FRED's raw levels mostly need a YoY change, but a rate such as unemployment is already
    # the figure to show, so the treatment comes from the series, not from the source.
    raw = make_raw(
        [
            ["fred", "UNRATE", "US", "2024-01-01", "labour", "monthly", 3.7, "pct"],
            ["fred", "UNRATE", "US", "2024-02-01", "labour", "monthly", 3.9, "pct"],
        ]
    )

    result = compute_indicator_rates(raw, TREATMENTS)

    assert list(result["rate_value"]) == [3.7, 3.9]
    assert (result["measure"] == "level_pct").all()
    assert (result["calculation_method"] == SOURCE_REPORTED).all()


def test_output_carries_each_rows_indicator_code_and_measure():
    raw = make_raw(
        [["eurostat", "prc_hicp_manr", "EA", "2024-01-01", "inflation", "monthly", 2.8, "u"]]
    )

    row = compute_indicator_rates(raw, TREATMENTS).iloc[0]

    assert row["indicator_code"] == "prc_hicp_manr"
    assert row["measure"] == "yoy_pct"


def test_a_series_with_no_treatment_is_skipped_and_logged(caplog):
    caplog.set_level(logging.WARNING)
    raw = make_raw(
        [
            ["fred", "NOTDECLARED", "US", "2024-01-01", "growth", "monthly", 1.0, "u"],
            ["eurostat", "prc_hicp_manr", "EA", "2024-01-01", "inflation", "monthly", 2.8, "u"],
        ]
    )

    result = compute_indicator_rates(raw, TREATMENTS)

    assert list(result["indicator_code"]) == ["prc_hicp_manr"]
    assert "fred/NOTDECLARED" in caplog.text


def test_unrecognized_frequency_is_skipped_and_logged(caplog):
    caplog.set_level(logging.WARNING)
    raw = make_raw([["fred", "XYZ", "US", "2024-01-01", "inflation", "weekly", 1.0, "u"]])

    result = compute_indicator_rates(raw, TREATMENTS)

    assert result.empty
    assert "weekly" in caplog.text


def test_row_order_in_the_input_does_not_affect_the_result():
    ordered = make_raw(
        [
            ["eurostat", "prc_hicp_manr", "EA", "2024-01-01", "inflation", "monthly", 2.8, "u"],
            ["eurostat", "prc_hicp_manr", "EA", "2024-02-01", "inflation", "monthly", 2.6, "u"],
        ]
    )
    shuffled = ordered.iloc[::-1].reset_index(drop=True)

    assert compute_indicator_rates(ordered, TREATMENTS).equals(
        compute_indicator_rates(shuffled, TREATMENTS)
    )


def test_empty_input_returns_empty_output_with_expected_columns():
    raw = make_raw([])

    result = compute_indicator_rates(raw, TREATMENTS)

    assert result.empty
    assert list(result.columns) == [
        "source",
        "indicator_code",
        "region",
        "indicator_type",
        "measure",
        "observation_date",
        "frequency",
        "rate_value",
        "calculation_method",
    ]


def test_decimal_valued_columns_are_handled_without_error():
    from decimal import Decimal

    raw = make_raw(
        [
            [
                "eurostat",
                "prc_hicp_manr",
                "EA",
                "2024-01-01",
                "inflation",
                "monthly",
                Decimal("2.8"),
                "u",
            ]
        ]
    )

    result = compute_indicator_rates(raw, TREATMENTS)

    assert isinstance(result.iloc[0]["rate_value"], float)
    assert result.iloc[0]["rate_value"] == pytest.approx(2.8)


@pytest.mark.parametrize(
    "code, frequency, prior_date, gap_date, current_date, current_date_without_prior",
    [
        ("CPILFESL", "monthly", "2023-01-01", "2023-02-01", "2024-01-01", "2024-02-01"),
        ("GDPC1", "quarterly", "2023-01-01", "2023-04-01", "2024-01-01", "2024-04-01"),
    ],
)
def test_yoy_matches_calendar_periods_even_when_observations_are_missing(
    code, frequency, prior_date, gap_date, current_date, current_date_without_prior
):
    dates = pd.date_range(
        prior_date, current_date_without_prior, freq="MS" if frequency == "monthly" else "QS"
    )
    rows = [
        [
            "fred",
            code,
            "US",
            day.strftime("%Y-%m-%d"),
            "growth",
            frequency,
            110.0 if day.strftime("%Y-%m-%d") == current_date else 100.0,
            "index",
        ]
        for day in dates
        if day.strftime("%Y-%m-%d") != gap_date
    ]

    result = compute_indicator_rates(make_raw(rows), TREATMENTS)

    assert result["observation_date"].tolist() == [current_date]
    assert result["rate_value"].tolist() == pytest.approx([10.0])
