"""How each macro series becomes rows in macro_indicator_rates: which measure it is, and whether
its raw value passes through or a year-over-year change is computed from it.

The treatment belongs to the series, not to its source. FRED serves both raw levels (CPI, GDP)
that need a YoY change and rates (unemployment, yields) that are already the figure to show, so
"FRED means compute, Eurostat means pass through" stops holding as soon as a source serves both.
Each source's registry (FRED_SERIES, EUROSTAT_DATASETS) declares both fields per series. This
module only validates them and indexes them by (source, indicator_code); it imports neither
source, so calculator.py stays free of provider dependencies.
"""

from collections.abc import Mapping
from dataclasses import dataclass

# What rate_value means for the series.
YOY_PCT = "yoy_pct"  # year-over-year percentage change, e.g. 3.2 means 3.2%
LEVEL_PCT = "level_pct"  # a rate that is itself a percentage: unemployment, a policy rate, a yield
INDEX = "index"  # an index level, e.g. a sentiment survey
MEASURES = frozenset({YOY_PCT, LEVEL_PCT, INDEX})

# How rate_value was derived from the raw value.
SOURCE_REPORTED = "source_reported"
YOY_PCT_CHANGE = "yoy_pct_change"
CALCULATION_METHODS = frozenset({SOURCE_REPORTED, YOY_PCT_CHANGE})


PERCENT = "percent"


@dataclass(frozen=True)
class SeriesTreatment:
    measure: str
    calculation_method: str


def served_unit(measure: str, source_unit: str) -> str:
    """The unit of a series' rate_value. source_unit describes the raw value, which only an index
    keeps: US CPI is stored raw as "Index 1982-1984=100", but its rate is a percentage."""
    return source_unit if measure == INDEX else PERCENT


def build_series_treatments(
    registries: Mapping[str, Mapping[str, Mapping]],
) -> dict[tuple[str, str], SeriesTreatment]:
    """registries: source name -> {indicator_code -> registry entry}. Raises ValueError on an
    entry with a missing or unknown measure or calculation_method, so a typo in a registry stops
    the run instead of silently dropping or mislabelling a series."""
    treatments = {}
    for source, series in registries.items():
        for code, entry in series.items():
            measure = entry.get("measure")
            method = entry.get("calculation_method")
            if measure not in MEASURES:
                raise ValueError(
                    f"{source}/{code}: measure {measure!r} is not one of {sorted(MEASURES)}."
                )
            if method not in CALCULATION_METHODS:
                raise ValueError(
                    f"{source}/{code}: calculation_method {method!r} is not one of "
                    f"{sorted(CALCULATION_METHODS)}."
                )
            if method == YOY_PCT_CHANGE and measure != YOY_PCT:
                raise ValueError(
                    f"{source}/{code}: a {YOY_PCT_CHANGE} series always produces {YOY_PCT}, "
                    f"not {measure!r}."
                )
            treatments[(source, code)] = SeriesTreatment(measure, method)
    return treatments
