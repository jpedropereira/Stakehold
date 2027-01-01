import logging
from datetime import date

import eurostat
import pandas as pd
from data_store.macro.series import MacroSeriesConfig
from data_store.provider_retry import with_retries

logger = logging.getLogger(__name__)

_OUTPUT_COLUMNS = [
    "indicator_code",
    "region",
    "observation_date",
    "indicator_type",
    "frequency",
    "value",
    "unit",
]


class EurostatMacroIndicatorSource:
    name = "eurostat"

    def __init__(self, *, max_retries: int = 3, backoff_base_seconds: float = 1.0):
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds

    def fetch(self, series: list[MacroSeriesConfig]) -> pd.DataFrame:
        frames = []
        for spec in series:
            data = self._fetch_one(spec)
            if data is not None and not data.empty:
                frame = _reshape(data, spec)
                if not frame.empty:
                    frames.append(frame)
                    continue
            logger.warning(
                "eurostat: no observations for %s (%s); check catalogue filters.",
                spec.indicator_code,
                spec.region,
            )
        return (
            pd.concat(frames, ignore_index=True)
            if frames
            else pd.DataFrame(columns=_OUTPUT_COLUMNS)
        )

    def _fetch_one(self, spec: MacroSeriesConfig) -> pd.DataFrame | None:
        """Retry each configured dataset slice independently."""
        return with_retries(
            lambda: eurostat.get_data_df(spec.source_code, flags=False, filter_pars=spec.filters),
            description=spec.source_code,
            log_prefix="eurostat",
            max_retries=self.max_retries,
            backoff_base_seconds=self.backoff_base_seconds,
        )


def _reshape(data: pd.DataFrame, spec: MacroSeriesConfig) -> pd.DataFrame:
    """Eurostat TSV data has dimension columns, geo/TIME_PERIOD, and dated columns."""
    geo_column = next((c for c in data.columns if c.startswith("geo")), None)
    if geo_column is None:
        logger.warning(
            "eurostat: %s response has no geo dimension column, skipping.", spec.source_code
        )
        return pd.DataFrame(columns=_OUTPUT_COLUMNS)

    # Match the configured slice defensively, including every selected dimension. A response
    # matching multiple rows cannot safely be assigned one indicator identity.
    for dimension, values in spec.filters.items():
        column = geo_column if dimension == "geo" else dimension
        if column not in data:
            logger.warning("eurostat: %s response lacks dimension %s.", spec.source_code, dimension)
            return pd.DataFrame(columns=_OUTPUT_COLUMNS)
        data = data.loc[data[column].isin(values)]
    if len(data) > 1:
        logger.warning(
            "eurostat: ambiguous slice for %s (%s), skipping.", spec.indicator_code, spec.region
        )
        return pd.DataFrame(columns=_OUTPUT_COLUMNS)

    dimensions = {*spec.filters, "freq", geo_column}
    dates = {}
    for column in data.columns:
        if column in dimensions:
            continue
        parsed = _parse_period(str(column))
        if parsed is None:
            logger.warning(
                "eurostat: %s has an unrecognized time period column %r, skipping it.",
                spec.source_code,
                column,
            )
            continue
        dates[column] = parsed
    long = data.melt(value_vars=list(dates), var_name="period", value_name="value")
    long = long.dropna(subset=["value"])
    long["observation_date"] = long["period"].map(dates)
    # Different returned labels must never become duplicate dates for the configured identity.
    if long["observation_date"].duplicated().any():
        logger.warning(
            "eurostat: ambiguous dates for %s (%s), skipping.", spec.indicator_code, spec.region
        )
        return pd.DataFrame(columns=_OUTPUT_COLUMNS)
    long["indicator_code"] = spec.indicator_code
    long["region"] = spec.region
    long["indicator_type"] = spec.indicator_type
    long["frequency"] = spec.frequency
    long["unit"] = spec.unit
    long["value"] = long["value"].astype(float)
    return long[_OUTPUT_COLUMNS].reset_index(drop=True)


def _parse_period(label: str) -> date | None:
    """Eurostat time-period column labels, as period-start dates -- matching the convention
    FRED's own series index already uses. Handles every format confirmed against a live call:
    'YYYY-Q#' (quarterly, e.g. namq_10_gdp's '2024-Q1'), 'YYYY-MM' (monthly, e.g.
    prc_hicp_manr's '2024-01'), and 'YYYY' (annual, for any future dataset added here)."""
    label = label.strip()
    try:
        if "Q" in label:
            year_str, quarter_str = label.split("-Q")
            year, quarter = int(year_str), int(quarter_str)
            return date(year, (quarter - 1) * 3 + 1, 1)
        if "-" in label:
            year_str, month_str = label.split("-")
            return date(int(year_str), int(month_str), 1)
        return date(int(label), 1, 1)
    except ValueError, IndexError:
        return None
