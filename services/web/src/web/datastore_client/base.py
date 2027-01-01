"""The DataStoreClient Protocol (MC-3), split from its HTTP implementation as portfolio_client and
auth_client are, so the macro page can be tested against a fake with no live data-store.

web calls data-store directly only for reference data that belongs to no user: macro series
today. Anything user-scoped still goes through portfolio (docs/architecture.md, "Talks to").

Field names mirror data-store's api/models.py MacroSeries/MacroPoint.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class MacroPoint:
    # The start of the period observed (month or quarter), not the publication date.
    date: date
    value: Decimal


@dataclass(frozen=True)
class MacroSeries:
    source: str
    code: str
    region: str
    category: str
    # "yoy_pct", "level_pct" or "index": what each value is.
    measure: str
    frequency: str
    # The unit of the served values ("percent" for the two percentage measures).
    unit: str
    # The whole series' coverage, whatever range was asked for.
    first_date: date
    last_date: date
    points: tuple[MacroPoint, ...]


class DataStoreClient(Protocol):
    # False for the client used when web has no data-store settings, so a page can say the data
    # isn't set up rather than that it couldn't be loaded.
    configured: bool

    async def get_macro_series(
        self, *, source: str, code: str, region: str, start: date, end: date
    ) -> MacroSeries:
        """One series' observations in [start, end]. Raises MacroSeriesNotFound for a series
        data-store has no rates for, DataStoreUnavailable for anything else that went wrong."""
        ...
