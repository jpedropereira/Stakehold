"""The catalogue declares how each raw series becomes rates."""

from collections.abc import Iterable
from dataclasses import dataclass, field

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
class MacroSeriesConfig:
    source: str
    source_code: str
    indicator_code: str
    region: str
    indicator_type: str
    frequency: str
    measure: str
    calculation_method: str
    unit: str
    filters: dict[str, list[str]] = field(default_factory=dict)
    enabled: bool = True


@dataclass(frozen=True)
class SeriesTreatment:
    measure: str
    calculation_method: str


def served_unit(measure: str, source_unit: str) -> str:
    """The unit of a series' rate_value. source_unit describes the raw value, which only an index
    keeps: US CPI is stored raw as "Index 1982-1984=100", but its rate is a percentage."""
    return source_unit if measure == INDEX else PERCENT


def build_series_treatments(
    catalogue: Iterable[MacroSeriesConfig],
) -> dict[tuple[str, str], SeriesTreatment]:
    """Validate treatments and retain the same treatment across regions sharing a series code."""
    treatments = {}
    for entry in catalogue:
        key = (entry.source, entry.indicator_code)
        measure = entry.measure
        method = entry.calculation_method
        if measure not in MEASURES:
            raise ValueError(f"{key}: measure {measure!r} is not one of {sorted(MEASURES)}.")
        if method not in CALCULATION_METHODS:
            raise ValueError(
                f"{key}: calculation_method {method!r} is not one of {sorted(CALCULATION_METHODS)}."
            )
        if method == YOY_PCT_CHANGE and measure != YOY_PCT:
            raise ValueError(f"{key}: measure must be {YOY_PCT} for {YOY_PCT_CHANGE}.")
        treatment = SeriesTreatment(measure, method)
        if key in treatments and treatments[key] != treatment:
            raise ValueError(f"{key}: inconsistent treatment across regions.")
        treatments[key] = treatment
    return treatments
