"""Pure arithmetic turning raw_macro_indicators into macro_indicator_rates, one series at a time --
no I/O, mirroring returns/calculator.py's split from returns/repository.py.
"""

import logging
from collections.abc import Mapping

import pandas as pd
from data_store.macro.series import SOURCE_REPORTED, YOY_PCT_CHANGE, SeriesTreatment

logger = logging.getLogger(__name__)

__all__ = ["SOURCE_REPORTED", "YOY_PCT_CHANGE", "compute_indicator_rates"]

_OUTPUT_COLUMNS = [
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

# A series is one (source, indicator_code, region). Headline and core CPI share a source, region
# and indicator_type, so the code is what keeps them apart.
_SERIES_KEY = ["source", "indicator_code", "region"]

_YOY_FREQUENCIES = {"monthly", "quarterly"}


def compute_indicator_rates(
    raw: pd.DataFrame, treatments: Mapping[tuple[str, str], SeriesTreatment]
) -> pd.DataFrame:
    """raw: source, indicator_code, region, observation_date, indicator_type, frequency, value,
    unit (any row order, as read back from raw_macro_indicators). treatments: (source,
    indicator_code) -> SeriesTreatment, from series.build_series_treatments.

    One output row per input row for which a rate is available. A source_reported series passes
    through unchanged, whatever its measure. A yoy_pct_change series matches each observation to
    the same calendar period a year earlier and omits rows without a prior-year value. A series
    with no treatment, or a yoy_pct_change series with an unsupported frequency, is skipped with
    a warning.
    """
    df = raw.sort_values([*_SERIES_KEY, "observation_date"]).reset_index(drop=True)
    # psycopg 3 returns decimal.Decimal for NUMERIC columns, which makes the pandas column
    # object-dtype and breaks shift/division -- see returns/calculator.py for the same cast.
    df["value"] = df["value"].astype("float64")

    frames = []
    for (source, code, region), group in df.groupby(_SERIES_KEY, sort=False):
        treatment = treatments.get((source, code))
        if treatment is None:
            logger.warning(
                "compute_indicator_rates: %s/%s (%s) has no declared treatment, skipping it. "
                "Declare its measure and calculation_method in the macro series catalogue.",
                source,
                code,
                region,
            )
            continue
        group = group.reset_index(drop=True)
        if treatment.calculation_method == SOURCE_REPORTED:
            group["rate_value"] = group["value"]
        else:
            frequency = group["frequency"].iloc[0]
            if frequency not in _YOY_FREQUENCIES:
                logger.warning(
                    "compute_indicator_rates: %s/%s (%s) has unrecognized frequency %r, "
                    "skipping it.",
                    source,
                    code,
                    region,
                    frequency,
                )
                continue
            dates = pd.to_datetime(group["observation_date"])
            values_by_date = pd.Series(group["value"].to_numpy(), index=dates)
            prior_year = (dates - pd.DateOffset(years=1)).map(values_by_date)
            group["rate_value"] = (group["value"] / prior_year - 1) * 100
            group = group.dropna(subset=["rate_value"])
        group["measure"] = treatment.measure
        group["calculation_method"] = treatment.calculation_method
        frames.append(group)

    if not frames:
        return pd.DataFrame(columns=_OUTPUT_COLUMNS)
    result = pd.concat(frames, ignore_index=True)
    return result[_OUTPUT_COLUMNS]
