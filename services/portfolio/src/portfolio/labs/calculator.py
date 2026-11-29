"""Pure backtest arithmetic for Labs: how a mix of assets, bought at its weights and held, would
have done over 1M, 3M, 6M, 1Y, 2Y, 5Y and the longest history every asset shares (Max), as %
returns in EUR. Nothing about the user's portfolio value enters into it.

No I/O, no datastore_client calls -- the caller fetches each asset's price series (for its
simple_return) and, for a non-EUR asset, the FX series for its currency, and hands them in as
plain data, the same split returns/calculator.py uses. Picking the FX pair (including mapping a
minor unit such as GBp to GBP, which data-store's TickerInfo.fx_currency already does) is the
caller's job too, so this module never looks at a currency code.

The rules, as agreed for the labs chunk (docs/roadmap-archive/labs.md):

- **Total return in EUR.** The conversion is eur_returns/calculator.py's (RK-5), shared with
  the risk path so the two give the same numbers: an asset's native growth is its r_local
  (simple_return: dividends included, splits already accounted for) chained from the anchor, and
  its EUR growth divides that by the FX rate from the same FxSeries (units of the currency per
  1 EUR, latest on or before each date). Labs prices on the union calendar, so it keeps the
  levels rather than chaining r_eur: an FX move then counts on days the asset itself didn't
  trade, and a flat price under a moving rate stays exact.
- **Calendars.** Assets are lined up on the union of their trading days, each carrying its last
  value forward on days it didn't trade.
- **Periods.** Every period ends on the last day every asset has data. A month period starts
  that many calendar months earlier, the day of the month clamped as web's rangeStart does;
  each asset's base is its value on or before that start. An asset whose history starts after a
  period's start doesn't cover it. The mix then holds only the assets that do, re-weighted to
  100%, and names the rest in `left_out`; it has no figure only when no asset covers the period.
  (Until LB-9 the mix needed every asset, so one ticker onboarded a month earlier blanked the
  mix from 3M to 5Y.)
- **Max** is each asset's whole history, so its start differs per row. The mix's Max starts on
  the earliest asset's first day, and each asset joins the mix on its own first day. Shortening
  Max to the history all assets share was the alternative; it was rejected (LB-9) because a new
  ticker then cut every asset's Max to that ticker's few weeks.
- **Buy and hold.** The mix is bought at its weights on each period's own start and not
  rebalanced: V(t) = sum of w_i * G_i(t) / G_i(start). Weights are normalized to sum to 1 over
  the assets that are available; an asset with no prices or no usable FX rate is reported as
  unavailable and left out. The one exception is an asset joining Max: on its first day the
  mix's value is split again by the target weights, normalized over every asset present by then,
  and held from there. Buying the newcomer with fresh money beside the drifted holdings was the
  alternative; it would need a time-weighted return to stay a percentage, whereas rebalancing
  keeps the mix's return a plain ratio of values.
- **Rebalancing (LF-2).** Beside buy and hold (`Rebalance.NONE`, the default), the mix can be
  split again by its target weights monthly, quarterly or yearly. It happens at the close of the
  last trading day, on the union calendar, of each calendar month, quarter (Mar/Jun/Sep/Dec) or
  year, strictly inside (start, end): `rebalance_dates`. An asset that didn't trade that day
  takes its carried-forward value, as everywhere else. Between those dates the mix is held, so
  each split is one more segment of the entry plan, beside Max's joins. A join on a rebalance
  date is one split. The schedule follows the calendar, not the period's start. Every N months
  from each period's own start was the alternative; it was rejected because the same mix would
  then rebalance on different days in different columns. Dividends need no rule of their own:
  simple_return already reinvests them in the paying asset, and a rebalance spreads that value
  like any other. Holding them as cash until the next rebalance was rejected: the calculator
  isn't given dividend amounts, and it would change the buy-and-hold figures too. Each asset's
  own row is unaffected.
- **Gaps.** A NULL simple_return after an asset's first day is a gap: data-store either judged
  that day implausible or couldn't anchor it to a prior close. It is bridged as a flat day and
  counted in the period's `gaps`, so a caller can say so. A read-only check of data-store's dev
  database on 2026-10-13, after the September 2026 ingest gap was repaired, found 464 such NULLs
  across 9.0M rows, almost all single days. Blanking any period that contains one was the
  alternative; it was rejected because a single suppressed spike would then hide years of
  figures.
"""

import calendar
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from portfolio.datastore_client.base import FxPoint, PricePoint
from portfolio.eur_returns.calculator import (
    NO_FX_SERIES,
    NO_HISTORY,
    EurReturns,
    FxSeries,
    Ineligible,
    eur_daily_returns,
)

# Match portfolio's other pct figures (return_snapshots' NUMERIC(18,8)). Quantized only at
# emission; the chained indexes stay at full Decimal precision.
_EIGHT_PLACES = Decimal("0.00000001")
_ONE = Decimal("1")

NO_FX_RATE = "no FX rate"
# Labs words a missing FX series as it always has; eur_returns' own reasons mapped to it.
_UNAVAILABLE_REASONS = {NO_HISTORY: NO_HISTORY, NO_FX_SERIES: NO_FX_RATE}


class Rebalance(StrEnum):
    """How often the mix is split again by its target weights (LF-2). NONE is buy and hold."""

    NONE = "none"
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    YEARLY = "yearly"


class Period(StrEnum):
    M1 = "1M"
    M3 = "3M"
    M6 = "6M"
    Y1 = "1Y"
    Y2 = "2Y"
    Y5 = "5Y"
    MAX = "Max"


_MONTHS = {
    Period.M1: 1,
    Period.M3: 3,
    Period.M6: 6,
    Period.Y1: 12,
    Period.Y2: 24,
    Period.Y5: 60,
}


@dataclass(frozen=True)
class AssetInput:
    ticker: str
    weight: Decimal  # any positive number; normalized over the available assets
    prices: Sequence[PricePoint]  # ascending by date; only simple_return is read
    # Units of the asset's currency per 1 EUR, ascending by date. None for a EUR asset; an empty
    # series means the currency has no rates, and the asset is unavailable.
    fx: Sequence[FxPoint] | None = None


@dataclass(frozen=True)
class PeriodReturn:
    start: date
    end: date
    covered: bool
    return_pct: Decimal | None  # None exactly when not covered
    gaps: int  # NULL returns bridged inside (start, end]
    # The mix's only: available assets that don't cover the period, in input order. The
    # unavailable ones are in BacktestResult.unavailable instead.
    left_out: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Row:
    ticker: str | None  # None for the mix
    weight: Decimal  # the weight actually used; 1 for the mix
    periods: dict[Period, PeriodReturn]


@dataclass(frozen=True)
class Unavailable:
    ticker: str
    reason: str


@dataclass(frozen=True)
class GrowthSeries:
    """Cumulative growth over one period: a point on its start date (0), then one per trading
    day of any asset up to its end. For Max, an asset that starts later has None points before
    its first day and 0 on it."""

    period: Period
    dates: list[date]
    mix: list[Decimal] | None  # None only when no asset covers the period
    assets: dict[str, list[Decimal | None] | None]  # None for an asset that doesn't cover it
    left_out: list[str]  # as PeriodReturn.left_out, for this period


@dataclass(frozen=True)
class BacktestResult:
    end_date: date | None  # None when no asset is available
    mix: Row | None
    assets: list[Row]  # available assets, in input order
    unavailable: list[Unavailable]
    growth: GrowthSeries | None


@dataclass(frozen=True)
class AssetSeries:
    """One available asset: its native growth index on each of its usable days, and its FX.
    Public for labs/risk.py (RK-8), which measures the same levels Labs prices, so the risk
    table and the period table describe one mix."""

    ticker: str
    weight: Decimal
    dates: list[date]  # the anchor, then each later price date
    native: list[Decimal]  # 1 on the anchor; gaps bridged as flat days
    gap_dates: list[date]
    fx: FxSeries | None  # None for a EUR asset
    returns: EurReturns  # what the levels were chained from, NULLs kept (risk's stream 1)

    @property
    def first(self) -> date:
        return self.dates[0]

    @property
    def last(self) -> date:
        return self.dates[-1]

    def _native_on(self, day: date) -> Decimal:
        return self.native[bisect_right(self.dates, day) - 1]

    def _fx_on(self, day: date) -> Decimal:
        return _ONE if self.fx is None else self.fx.on(day)

    def growth(self, day: date, start: date) -> Decimal:
        """G(day) / G(start), both taken on or before the date. Written as two ratios rather
        than dividing EUR values, so a flat price under a moving rate stays exact."""
        native = self._native_on(day) / self._native_on(start)
        return native * self._fx_on(start) / self._fx_on(day)

    def gaps_between(self, start: date, end: date) -> int:
        return sum(1 for day in self.gap_dates if start < day <= end)


def compute_backtest(
    assets: Sequence[AssetInput],
    *,
    growth_period: Period,
    rebalance: Rebalance = Rebalance.NONE,
) -> BacktestResult:
    """Every period's return for each available asset and for the mix, plus the daily growth
    series for `growth_period`, with the mix rebalanced as `rebalance` says. Raises ValueError
    for a mix that can't be backtested at all (no assets, a duplicate ticker, a weight that
    isn't positive) -- the endpoint validates these first, so reaching here with one is a
    caller bug."""
    _validate(assets)

    series: list[AssetSeries] = []
    unavailable: list[Unavailable] = []
    for asset in assets:
        built = build_series(asset)
        if isinstance(built, Unavailable):
            unavailable.append(built)
        else:
            series.append(built)

    if not series:
        return BacktestResult(
            end_date=None, mix=None, assets=[], unavailable=unavailable, growth=None
        )

    total_weight = sum(s.weight for s in series)
    weights = {s.ticker: s.weight / total_weight for s in series}
    end = min(s.last for s in series)
    starts = {period: _period_start(period, end, series) for period in Period}

    asset_rows = []
    for s in series:
        periods = {
            period: _asset_period(s, _asset_start(period, s, starts), end) for period in Period
        }
        asset_rows.append(Row(ticker=s.ticker, weight=weights[s.ticker], periods=periods))

    mix_periods = {
        period: _mix_period(series, weights, period, starts[period], end, rebalance)
        for period in Period
    }
    mix = Row(ticker=None, weight=_ONE, periods=mix_periods)

    growth = _growth_series(series, weights, growth_period, starts[growth_period], end, rebalance)
    return BacktestResult(
        end_date=end, mix=mix, assets=asset_rows, unavailable=unavailable, growth=growth
    )


def _validate(assets: Sequence[AssetInput]) -> None:
    if not assets:
        raise ValueError("A backtest needs at least one asset.")
    tickers = [asset.ticker for asset in assets]
    duplicates = sorted({t for t in tickers if tickers.count(t) > 1})
    if duplicates:
        raise ValueError(f"Duplicate tickers in the mix: {', '.join(duplicates)}.")
    for asset in assets:
        if asset.weight <= 0:
            raise ValueError(f"{asset.ticker}'s weight must be positive, got {asset.weight}.")


def build_series(asset: AssetInput) -> AssetSeries | Unavailable:
    """The asset's levels, or why it can't be backtested."""
    returns = eur_daily_returns(asset.prices, asset.fx)
    if isinstance(returns, Ineligible):
        return Unavailable(asset.ticker, _UNAVAILABLE_REASONS[returns.reason])

    # The levels start at 1 on the anchor. Every NULL return after it is a gap, bridged as a flat
    # day.
    dates = [returns.anchor, *returns.dates]
    native = [_ONE]
    gap_dates = []
    for day, r_local in zip(returns.dates, returns.r_local):
        if r_local is None:
            gap_dates.append(day)
            factor = _ONE
        else:
            factor = _ONE + r_local
        native.append(native[-1] * factor)
    return AssetSeries(asset.ticker, asset.weight, dates, native, gap_dates, returns.fx, returns)


def growth_line(asset: AssetInput, dates: Sequence[date]) -> list[Decimal] | None:
    """`asset`'s cumulative growth from dates[0] on each of `dates`, priced and quantized as an
    asset's growth line is, for a line drawn beside them: the benchmark's (RK-13). None when the
    asset can't be priced or starts after dates[0]."""
    s = build_series(asset)
    if isinstance(s, Unavailable) or s.first > dates[0]:
        return None
    return [_quantize(s.growth(day, dates[0]) - _ONE) for day in dates]


def rebalance_dates(
    days: Sequence[date], start: date, end: date, rebalance: Rebalance
) -> list[date]:
    """The days the mix is split again: the last of `days` (ascending, the union calendar) in
    each calendar month, quarter or year, strictly inside (start, end). The start is where the
    mix is bought and the end is its last figure, so a split on either would change nothing.
    Public for labs/risk.py, so the risk table's mix rebalances on the same days. Takes
    portfolio's spelling too ("monthly"), and refuses anything else with a ValueError."""
    rebalance = Rebalance(rebalance)
    if rebalance is Rebalance.NONE:
        return []
    inside = [day for day in days if start < day <= end]
    return [
        day
        for day, following in zip(inside, inside[1:])
        if _boundary(day, rebalance) != _boundary(following, rebalance)
    ]


def _boundary(day: date, rebalance: Rebalance) -> tuple[int, int]:
    if rebalance is Rebalance.MONTHLY:
        return day.year, day.month
    if rebalance is Rebalance.QUARTERLY:
        return day.year, (day.month - 1) // 3
    if rebalance is Rebalance.YEARLY:
        return day.year, 0
    raise ValueError(f"no calendar boundary for {rebalance!r}")


def _period_start(period: Period, end: date, series: list[AssetSeries]) -> date:
    """The mix's start. For Max, that is the earliest first day; each asset's own Max starts on
    its own first day (_asset_start)."""
    if period is Period.MAX:
        return min(s.first for s in series)
    return _months_before(end, _MONTHS[period])


def _asset_start(period: Period, s: AssetSeries, starts: dict[Period, date]) -> date:
    return s.first if period is Period.MAX else starts[period]


def _months_before(day: date, months: int) -> date:
    """`months` calendar months before `day`, the day of the month clamped to the target
    month's length -- the same rule as web's portfolio_chart.js rangeStart."""
    year, month_index = divmod(day.year * 12 + day.month - 1 - months, 12)
    last_day = calendar.monthrange(year, month_index + 1)[1]
    return date(year, month_index + 1, min(day.day, last_day))


def _covers(s: AssetSeries, start: date, end: date) -> bool:
    # start > end happens only for an asset whose first day is after the common end, when the
    # assets' histories don't overlap at all.
    return s.first <= start <= end


def _members(
    series: list[AssetSeries], period: Period, start: date, end: date
) -> list[AssetSeries]:
    """The assets the mix holds over a period: for Max, every asset with a day on or before the
    end (each joins on its first day); otherwise those covering the whole period."""
    if period is Period.MAX:
        return [s for s in series if s.first <= end]
    return [s for s in series if _covers(s, start, end)]


def _left_out(series: list[AssetSeries], members: list[AssetSeries]) -> list[str]:
    held = {s.ticker for s in members}
    return [s.ticker for s in series if s.ticker not in held]


# One segment of the mix: from its date, the members held at their re-normalized weights.
_Segment = tuple[date, list[AssetSeries]]


def _entry_plan(
    members: list[AssetSeries], period: Period, start: date, rebalances: list[date]
) -> list[_Segment]:
    """Bought on `start`, split again on each rebalance date, and, for Max, on each later first
    day. A join on a rebalance date is one split."""
    entries = {start, *rebalances}
    if period is Period.MAX:
        entries |= {s.first for s in members}
    return [(entry, [s for s in members if s.first <= entry]) for entry in sorted(entries)]


def _trading_days(series: list[AssetSeries], start: date, end: date) -> list[date]:
    """The union calendar inside (start, end]: every day any available asset traded."""
    return sorted({day for s in series for day in s.dates if start < day <= end})


def _segment_value(segment: _Segment, weights: dict[str, Decimal], day: date) -> Decimal:
    entry, held = segment
    total = sum(weights[s.ticker] for s in held)
    return sum(weights[s.ticker] / total * s.growth(day, entry) for s in held)


class _MixCurve:
    """V(day) / V(start) for an entry plan: each earlier segment's growth up to the next entry,
    chained once here, times the current segment's growth since its entry."""

    def __init__(self, plan: list[_Segment], weights: dict[str, Decimal]):
        self._plan = plan
        self._weights = weights
        self._entries = [entry for entry, _ in plan]
        self._bases = [_ONE]
        for segment, (following, _) in zip(plan, plan[1:]):
            self._bases.append(self._bases[-1] * _segment_value(segment, weights, following))

    def value(self, day: date) -> Decimal:
        k = bisect_right(self._entries, day) - 1
        return self._bases[k] * _segment_value(self._plan[k], self._weights, day)


def _asset_period(s: AssetSeries, start: date, end: date) -> PeriodReturn:
    if not _covers(s, start, end):
        return PeriodReturn(start=start, end=end, covered=False, return_pct=None, gaps=0)
    return PeriodReturn(
        start=start,
        end=end,
        covered=True,
        return_pct=_quantize(s.growth(end, start) - _ONE),
        gaps=s.gaps_between(start, end),
    )


def _mix_period(
    series: list[AssetSeries],
    weights: dict[str, Decimal],
    period: Period,
    start: date,
    end: date,
    rebalance: Rebalance,
) -> PeriodReturn:
    members = _members(series, period, start, end)
    left_out = _left_out(series, members)
    if not members:
        return PeriodReturn(
            start=start, end=end, covered=False, return_pct=None, gaps=0, left_out=left_out
        )
    rebalances = rebalance_dates(_trading_days(series, start, end), start, end, rebalance)
    value = _MixCurve(_entry_plan(members, period, start, rebalances), weights).value(end)
    gaps = sum(s.gaps_between(max(start, s.first), end) for s in members)
    return PeriodReturn(
        start=start,
        end=end,
        covered=True,
        return_pct=_quantize(value - _ONE),
        gaps=gaps,
        left_out=left_out,
    )


def _growth_series(
    series: list[AssetSeries],
    weights: dict[str, Decimal],
    period: Period,
    start: date,
    end: date,
    rebalance: Rebalance,
) -> GrowthSeries:
    members = _members(series, period, start, end)
    left_out = _left_out(series, members)
    trading_days = _trading_days(series, start, end)
    dates = [start, *trading_days]

    assets: dict[str, list[Decimal | None] | None] = {s.ticker: None for s in series}
    for s in members:
        own_start = max(start, s.first)
        assets[s.ticker] = [
            None if day < own_start else _quantize(s.growth(day, own_start) - _ONE) for day in dates
        ]

    mix = None
    if members:
        rebalances = rebalance_dates(trading_days, start, end, rebalance)
        curve = _MixCurve(_entry_plan(members, period, start, rebalances), weights)
        mix = [_quantize(curve.value(day) - _ONE) for day in dates]
    return GrowthSeries(period=period, dates=dates, mix=mix, assets=assets, left_out=left_out)


def _quantize(value: Decimal) -> Decimal:
    return value.quantize(_EIGHT_PLACES, rounding=ROUND_HALF_UP)
