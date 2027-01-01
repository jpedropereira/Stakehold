"""Which way a macro series is moving (MC-7): its change over some months, and a word for it.

Pure. The rule and the data behind it are in docs/macro-ui.md.
"""

from collections.abc import Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from web.datastore_client.base import MacroPoint

# Percentage points, compared with the change rounded to one decimal, as the page shows it.
STEADY_BELOW = Decimal("0.2")

RISING, EASING, STEADY = "rising", "easing", "steady"


def _months_before(day: date, months: int) -> date:
    """`day` is a period start, always the first of a month, so every result exists."""
    index = day.year * 12 + day.month - 1 - months
    return date(index // 12, index % 12 + 1, 1)


def change_over(points: Sequence[MacroPoint], months: int) -> Decimal | None:
    """The latest value less the one dated exactly `months` earlier, in the series' own unit.
    None when that period isn't there.

    Matched by date, not by counting points: series have gaps (US CPI has no October 2025), and
    counting across one would compare the wrong periods. `points` are in date order.
    """
    if not points:
        return None
    latest = points[-1]
    earlier = _months_before(latest.date, months)
    return next((latest.value - p.value for p in reversed(points) if p.date == earlier), None)


def direction(change: Decimal | None) -> str | None:
    """The word for a change in percentage points, or None when there's no change to judge."""
    if change is None:
        return None
    # Rounded as formatting.signed_points1 does, so the word never contradicts the figure.
    shown = change.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    if abs(shown) < STEADY_BELOW:
        return STEADY
    return RISING if shown > 0 else EASING
