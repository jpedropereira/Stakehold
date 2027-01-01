"""The /macro page's view model: the snapshot tiles (MC-7), and the growth and inflation charts
(MC-3), US against the euro area.

Pure: api/macro.py fetches the series and hands over what each call returned, a MacroSeries or
the exception it raised, and this decides what the page shows. See docs/macro-ui.md.

The series are hard-coded, the issues' headline ones, rather than every series in a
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
from web.macro_trend import change_over, direction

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
# Core CPI rather than core PCE, so the US tile pairs with headline CPI and with core HICP.
US_CORE_CPI = SeriesKey("fred", "CPILFESL", "US")
EA_CORE_HICP = SeriesKey("eurostat", "prc_hicp_minr_core", "EA")
US_UNEMPLOYMENT = SeriesKey("fred", "UNRATE", "US")
EA_UNEMPLOYMENT = SeriesKey("eurostat", "une_rt_m", "EA")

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


@dataclass(frozen=True)
class _TileSpec:
    label: str
    key: SeriesKey
    # The publication the figure comes from. data-store holds no publication dates.
    release: str


# One group per region, with the same tiles in the same order.
_SNAPSHOT = {
    "US": (
        _TileSpec("Inflation", US_CPI, "CPI, BLS"),
        _TileSpec("Core inflation", US_CORE_CPI, "CPI, BLS"),
        _TileSpec("GDP growth", US_GDP, "GDP, BEA"),
        _TileSpec("Unemployment", US_UNEMPLOYMENT, "Employment Situation, BLS"),
    ),
    "EA": (
        _TileSpec("Inflation", EA_HICP, "HICP, Eurostat"),
        _TileSpec("Core inflation", EA_CORE_HICP, "HICP, Eurostat"),
        _TileSpec("GDP growth", EA_GDP, "GDP, Eurostat"),
        _TileSpec("Unemployment", EA_UNEMPLOYMENT, "Unemployment, Eurostat"),
    ),
}

# Every series the page needs, once each: the charts' four are tiles too.
SERIES_KEYS = tuple(
    dict.fromkeys(
        [key for spec in _CHARTS for key in spec.series]
        + [tile.key for tiles in _SNAPSHOT.values() for tile in tiles]
    )
)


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
class SnapshotTile:
    label: str
    release: str
    # Why there's no figure; everything below is None then.
    empty_reason: str | None = None
    period: str | None = None
    # Fractions, as RegionSummary.value. A change is None when its earlier period is missing.
    value: Decimal | None = None
    change_3m: Decimal | None = None
    change_12m: Decimal | None = None
    # "rising", "easing" or "steady", from the 3-month change; None without one.
    direction: str | None = None


@dataclass(frozen=True)
class SnapshotGroup:
    region: str
    label: str
    tiles: tuple[SnapshotTile, ...]


@dataclass(frozen=True)
class MacroPage:
    not_configured: bool
    charts: tuple[MacroChart, ...]
    snapshot: tuple[SnapshotGroup, ...] = ()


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


def _build_tile(spec: _TileSpec, result: object) -> SnapshotTile:
    if isinstance(result, MacroSeries) and result.points:
        change_3m = change_over(result.points, 3)
        change_12m = change_over(result.points, 12)
        latest = result.points[-1]
        return SnapshotTile(
            label=spec.label,
            release=spec.release,
            period=period_label(latest.date, result.frequency),
            value=latest.value / 100,
            change_3m=None if change_3m is None else change_3m / 100,
            change_12m=None if change_12m is None else change_12m / 100,
            direction=direction(change_3m),
        )
    quiet = isinstance(result, (MacroSeries, MacroSeriesNotFound))
    reason = "No data yet." if quiet else "Couldn't be loaded."
    return SnapshotTile(spec.label, spec.release, empty_reason=reason)


def build_macro_page(results: Mapping[SeriesKey, object]) -> MacroPage:
    """`results` maps each of SERIES_KEYS to its MacroSeries, or to the exception its call
    raised. A key that's missing counts as a failed call."""
    if any(isinstance(result, DataStoreNotConfigured) for result in results.values()):
        return MacroPage(not_configured=True, charts=())
    return MacroPage(
        not_configured=False,
        charts=tuple(_build_chart(spec, results) for spec in _CHARTS),
        snapshot=tuple(
            SnapshotGroup(
                region,
                _REGION_LABELS[region],
                tuple(_build_tile(tile, results.get(tile.key)) for tile in tiles),
            )
            for region, tiles in _SNAPSHOT.items()
        ),
    )
