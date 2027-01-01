"""The fake data-store client review_pages.py serves /macro from (MC-3). Its own file because
review_fakes.py is near the repo's 64KB limit.

The series are made up but shaped like the real ones, so the charts look as they will: US growth
and inflation from 2000, the euro area starting later (a shorter line beside the other), a
recession-like dip below zero in growth, and inflation running above the 2% target for a stretch
and below zero once. The other four feed only the snapshot tiles (MC-7), which between them show
all three directions and a missing comparison. Deterministic, so every run shows the same page.
"""

import math
from datetime import date
from decimal import Decimal

_LAST_MONTH = date(2026, 10, 1)
_LAST_QUARTER = date(2026, 7, 1)


def _periods(first: date, last: date, step_months: int) -> list[date]:
    days, year, month = [], first.year, first.month
    while (year, month) <= (last.year, last.month):
        days.append(date(year, month, 1))
        month += step_months
        year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    return days


def _value(i: int, base: float, swing: float, period: float, phase: float, dips) -> Decimal:
    """A smooth cycle around `base`, with each (start, length, depth) in `dips` pulled down."""
    value = base + swing * math.sin(2 * math.pi * i / period + phase)
    for start, length, depth in dips:
        if start <= i < start + length:
            value -= depth * math.sin(math.pi * (i - start) / length)
    return Decimal(f"{value:.1f}")


def _snapshot_series(key, category, measure, values, last=_LAST_MONTH, missing=()):
    """A short monthly series ending at `last`; `missing` counts months back from it to drop."""
    from web.datastore_client.base import MacroPoint, MacroSeries

    days = _periods(date(last.year - 1, last.month, 1), last, 1)
    kept = [i for i in range(len(days)) if len(days) - 1 - i not in missing]
    return MacroSeries(
        source=key[0],
        code=key[1],
        region=key[2],
        category=category,
        measure=measure,
        frequency="monthly",
        unit="percent",
        first_date=days[kept[0]],
        last_date=days[-1],
        points=tuple(MacroPoint(days[i], Decimal(values[i])) for i in kept),
    )


def _series(key, frequency, first, last, base, swing, period, phase, dips=()):
    from web.datastore_client.base import MacroPoint, MacroSeries

    days = _periods(first, last, 3 if frequency == "quarterly" else 1)
    return MacroSeries(
        source=key[0],
        code=key[1],
        region=key[2],
        category="growth" if frequency == "quarterly" else "inflation",
        measure="yoy_pct",
        frequency=frequency,
        unit="percent",
        first_date=days[0],
        last_date=days[-1],
        points=tuple(
            MacroPoint(day, _value(i, base, swing, period, phase, dips))
            for i, day in enumerate(days)
        ),
    )


def review_series() -> dict:
    us_gdp = ("fred", "GDPC1", "US")
    ea_gdp = ("eurostat", "namq_10_gdp", "EA")
    us_cpi = ("fred", "CPIAUCSL", "US")
    ea_hicp = ("eurostat", "prc_hicp_minr", "EA")
    us_core = ("fred", "CPILFESL", "US")
    ea_core = ("eurostat", "prc_hicp_minr_core", "EA")
    us_jobless = ("fred", "UNRATE", "US")
    ea_jobless = ("eurostat", "une_rt_m", "EA")
    return {
        us_core: _snapshot_series(
            us_core,
            "inflation",
            "yoy_pct",
            "2.6 2.6 2.5 2.5 2.6 2.7 2.8 2.6 2.5 2.4 2.5 2.6 2.9".split(),
        ),
        ea_core: _snapshot_series(
            ea_core,
            "inflation",
            "yoy_pct",
            "2.4 2.4 2.3 2.3 2.3 2.2 2.6 2.4 2.5 2.4 2.5 2.6 2.4".split(),
        ),
        # Easing, with no figure a year earlier (the real series has a gap like it).
        us_jobless: _snapshot_series(
            us_jobless,
            "labour",
            "level_pct",
            "4.4 4.5 4.4 4.3 4.4 4.3 4.3 4.3 4.3 4.3 4.2 4.2 4.0".split(),
            missing=(12,),
        ),
        # No figure three months earlier, so no direction.
        ea_jobless: _snapshot_series(
            ea_jobless,
            "labour",
            "level_pct",
            "6.3 6.3 6.3 6.3 6.4 6.4 6.4 6.4 6.4 6.5 6.5 6.5 6.6".split(),
            missing=(3,),
        ),
        # Dips at 2008-09 (quarters 34-40) and 2020 (quarters 80-83).
        us_gdp: _series(
            us_gdp,
            "quarterly",
            date(2000, 1, 1),
            _LAST_QUARTER,
            base=2.3,
            swing=0.8,
            period=24,
            phase=0,
            dips=[(34, 7, 6.0), (80, 4, 10.0)],
        ),
        ea_gdp: _series(
            ea_gdp,
            "quarterly",
            date(2004, 1, 1),
            _LAST_QUARTER,
            base=1.4,
            swing=0.7,
            period=22,
            phase=1,
            dips=[(18, 7, 6.5), (64, 4, 13.0)],
        ),
        # A 2021-23 surge (months 252-288) and one stretch below zero around 2009.
        us_cpi: _series(
            us_cpi,
            "monthly",
            date(2000, 1, 1),
            _LAST_MONTH,
            base=2.3,
            swing=0.6,
            period=48,
            phase=0,
            dips=[(108, 12, 3.6), (252, 36, -6.5)],
        ),
        ea_hicp: _series(
            ea_hicp,
            "monthly",
            date(2002, 1, 1),
            _LAST_MONTH,
            base=1.8,
            swing=0.5,
            period=54,
            phase=2,
            dips=[(84, 12, 2.6), (234, 30, -8.5)],
        ),
    }


class FakeDataStore:
    """Serves review_series() whatever range is asked: the page always asks for all of it."""

    configured = True

    def __init__(self):
        self._series = review_series()

    async def get_macro_series(self, *, source, code, region, start, end):
        from web.datastore_client.errors import MacroSeriesNotFound

        series = self._series.get((source, code, region))
        if series is None:
            raise MacroSeriesNotFound(f"{source}/{code}/{region}")
        return series
