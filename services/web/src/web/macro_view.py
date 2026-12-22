"""The /macro page's view model (MC-3): growth and inflation, US against the euro area.

Pure: api/macro.py fetches the four series and hands over what each call returned, a MacroSeries
or the exception it raised, and this decides what the page shows. See docs/macro-ui.md.

The series are hard-coded, the issue's four headline ones, rather than every series in a
category from data-store's catalogue: since MC-4 that would also pull core CPI, core PCE and
industrial production into the same two charts. Each chart is one frequency (growth quarterly,
inflation monthly), so its regions share one axis of period-start dates.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from web.datastore_client.base import MacroSeries
from web.datastore_client.errors import DataStoreNotConfigured, MacroSeriesNotFound

# Both the Fed (PCE) and the ECB (HICP) aim at 2% a year. Drawn on the inflation chart as a
# reference, not as a judgement of either series.
INFLATION_TARGET = Decimal("2")

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True)
class SeriesKey:
    source: str
    code: str
    region: str


US_GDP = SeriesKey("fred", "GDPC1", "US")
EA_GDP = SeriesKey("eurostat", "namq_10_gdp", "EA")
US_CPI = SeriesKey("fred", "CPIAUCSL", "US")
# prc_hicp_minr (ECOICOP version 2), not prc_hicp_manr, which Eurostat froze at December 2025.
EA_HICP = SeriesKey("eurostat", "prc_hicp_minr", "EA")

_REGION_LABELS = {"US": "US", "EA": "Euro area"}
# The region as an adjective inside a sentence ("No euro-area growth data yet."); a note that
# starts with it capitalizes its first letter.
_REGION_ADJECTIVES = {"US": "US", "EA": "euro-area"}


@dataclass(frozen=True)
class _ChartSpec:
    key: str
    title: str
    frequency: str
    series: tuple[SeriesKey, ...]
    target: Decimal | None


_CHARTS = (
    _ChartSpec("growth", "Growth", "quarterly", (US_GDP, EA_GDP), None),
    _ChartSpec("inflation", "Inflation", "monthly", (US_CPI, EA_HICP), INFLATION_TARGET),
)

SERIES_KEYS = tuple(key for spec in _CHARTS for key in spec.series)


@dataclass(frozen=True)
class RegionSummary:
    region: str
    label: str
    # The latest period, as the chart labels it ("Q3 2026", "Oct 2026").
    period: str
    # A fraction (0.031 for 3.1%), so the template formats it with the pct1 filter.
    value: Decimal


@dataclass(frozen=True)
class MacroChart:
    key: str
    title: str
    canvas_id: str
    data_id: str
    # The data island static/macro_chart.js draws from; None when no region has a point.
    payload: dict | None
    summaries: tuple[RegionSummary, ...]
    # One sentence per region left off the chart, and why.
    notes: tuple[str, ...]
    empty_reason: str | None


@dataclass(frozen=True)
class MacroPage:
    not_configured: bool
    charts: tuple[MacroChart, ...]


def period_label(day: date, frequency: str) -> str:
    """A period-start date as its period: "Q3 2026" for a quarter, "Oct 2026" for a month."""
    if frequency == "quarterly":
        return f"Q{(day.month - 1) // 3 + 1} {day.year}"
    return f"{_MONTHS[day.month - 1]} {day.year}"


def _build_chart(spec: _ChartSpec, results: Mapping[SeriesKey, object]) -> MacroChart:
    loaded: list[MacroSeries] = []
    notes: list[str] = []
    failed = 0
    what = spec.title.lower()
    for key in spec.series:
        result = results.get(key)
        subject = f"{_REGION_ADJECTIVES[key.region]} {what}"
        if isinstance(result, MacroSeries) and result.points:
            loaded.append(result)
        elif isinstance(result, MacroSeries) or isinstance(result, MacroSeriesNotFound):
            # Nothing stored yet, or a range with no rows: a quiet series, not a broken one.
            notes.append(f"No {subject} data yet.")
        else:
            failed += 1
            notes.append(f"{subject[0].upper()}{subject[1:]} couldn't be loaded.")

    canvas_id, data_id = f"macro-{spec.key}-chart", f"macro-{spec.key}-data"
    if not loaded:
        # A failure must never read as "nothing yet". When only some calls failed, the notes
        # stay, so the reader sees which region failed and which simply has no data.
        if not failed:
            reason, kept = f"No {what} data yet.", ()
        elif failed == len(spec.series):
            reason, kept = f"{spec.title} couldn't be loaded.", ()
        else:
            reason, kept = f"{spec.title} couldn't be loaded.", tuple(notes)
        return MacroChart(spec.key, spec.title, canvas_id, data_id, None, (), kept, reason)

    dates = sorted({point.date for series in loaded for point in series.points})
    payload = {
        "dates": [day.isoformat() for day in dates],
        "periods": [period_label(day, spec.frequency) for day in dates],
        "series": [
            {
                "region": series.region,
                "label": _REGION_LABELS[series.region],
                "values": [
                    float(by_date[day]) if day in by_date else None
                    for by_date in [{p.date: p.value for p in series.points}]
                    for day in dates
                ],
            }
            for series in loaded
        ],
        "target": float(spec.target) if spec.target is not None else None,
    }
    summaries = tuple(
        RegionSummary(
            region=series.region,
            label=_REGION_LABELS[series.region],
            period=period_label(series.points[-1].date, spec.frequency),
            value=series.points[-1].value / 100,
        )
        for series in loaded
    )
    return MacroChart(
        spec.key, spec.title, canvas_id, data_id, payload, summaries, tuple(notes), None
    )


def build_macro_page(results: Mapping[SeriesKey, object]) -> MacroPage:
    """`results` maps each of SERIES_KEYS to its MacroSeries, or to the exception its call
    raised. A key that's missing counts as a failed call."""
    if any(isinstance(result, DataStoreNotConfigured) for result in results.values()):
        return MacroPage(not_configured=True, charts=())
    return MacroPage(
        not_configured=False, charts=tuple(_build_chart(spec, results) for spec in _CHARTS)
    )
