"""The backtest's risk table (RK-8): spec §5.1-5.5 per standard window for the buy-and-hold mix
and for each asset, plus the mix's drawdown series for the growth chart. The rules are in
docs/domain/risk.md, cited by section and rule number.

Pure, like labs/calculator.py: the caller fetches the risk-free series and hands it in. This is
the bridge between Labs and the risk library: risk/ imports nothing from portfolio, so the code
that turns Labs' series into `ReturnSeries` lives here. The measures themselves are
risk/single_series.py's.

The rules, as agreed for RK-8 (docs/roadmap-archive/risk.md):

- **Windows** are the spec's 1Y, 3Y, 5Y, 10Y and Max (§4.5), not Labs' periods, so periods under
  a year never get risk figures. They all end on Labs' end date, the last day every asset has.
- **One common window for every row (R10).** Max starts on the latest first day among the
  assets, and `limited_by` names whose. A window starting before that is uncovered on every row,
  the mix's and each asset's, with "limited by X (history from <date>)" and no figures. An asset
  with ten years of history therefore shows no 10Y beside a two-year-old one: the table compares
  like with like, and Labs' period table still shows each asset's own returns. Showing each row
  over whatever it covers was the alternative; it was rejected because one table would then mix
  rows over different windows. A consequence is that every covered window holds every asset, so
  the mix here needs neither LB-9's re-weighting nor Max's rebalancing as assets join.
- **The mix drifts (R3).** It is bought at its weights on each window's start and held:
  V(t) = Σ wᵢ · Lᵢ(t) / Lᵢ(start), on the union calendar, with Lᵢ the asset's EUR level exactly
  as Labs prices it (native index over FX, each on or before the date). Its daily return is
  V(t) / V(t−1) − 1. A day an asset didn't trade carries its level forward, a 0% move (R7), which
  VaR's day mask removes. The levels are converted to floats once and weighted with numpy:
  per-day Decimal sums over five windows and up to 50 assets would cost seconds, and float
  rounding is far below a risk figure's sampling error. A unit test checks that the 1Y and 5Y
  cumulative returns match Labs' Decimal ones. With rebalancing (LF-2), the mix is split again
  by its weights on the calculator's own `rebalance_dates` for the window, and the table's label
  names the choice (`label_for`). Each split starts a new segment, scaled by the value the one
  before it ended on, so both paths rebalance one mix on the same days. Labs' period table and
  this table would otherwise describe different mixes. The weekly series, bought on the Friday
  on or before the window's start, counts its rebalance dates from the window's start too: a
  month-end between that Friday and the start would otherwise be a split the daily figures
  never make.
- **Gaps (R5).** The mix's return on a day any asset's return is NULL is a gap, None, while the
  levels stay bridged as Labs builds them. An asset's own row is its r_eur from eur_returns/
  (spec stream 1) on its own calendar, NULLs kept.
- **Frequencies (§4.3).** Cumulative return, CAGR, drawdown and VaR are daily. Volatility,
  downside deviation, Sharpe and Sortino are weekly, compounded to W-FRI weeks (R6). The weekly
  figures take the whole weeks ending inside the window, so the mix's weekly series is bought on
  the Friday on or before the window's start, where its first week starts, when every asset's
  history reaches it. Bought on the window's start instead, its first week was partial and
  dropped, leaving a one-year mix 51 weeks, under the 52-week minimum, beside assets with 52.
  Near the common start (Max) it is bought on the window's start, and its first week is dropped
  as any series' first partial week is.
- **VaR (§5.5)** uses the days every asset traded (R7, var_mask.py): a price row that isn't a
  zero-volume, flat one (`eur_returns.traded_dates`, RK-31). It carries
  `nonsync_daily` when the row includes a non-EUR asset. `TickerInfo` has no exchange, so the
  rule is by currency: EUR-listed assets close at about the same time, and anything else is
  FX-converted at a time that matches neither close.
- **No risk-free data** (none stored, or the fetch failed) greys downside deviation, Sharpe and
  Sortino with the caller's reason. They are never computed against rf = 0 (RK-4). So does a
  series with no rate on or before the common start, unless that day is before the series began
  (R4): data-store's rates then stopped updating before the window.
- **Relative to the benchmark (RK-13, §5.6).** Every covered window of every row, the mix's and
  each asset's, gets beta, correlation, tracking error and information ratio against the
  request's benchmark, from the row's own weekly series (the mix's re-based at the window's
  start) and the benchmark's (risk/relative.py). A window the benchmark doesn't cover is greyed,
  "benchmark history too short (from <date>)", and never measured against another index. An
  unavailable benchmark greys them with its reason. The benchmark doesn't move the common
  window: it isn't one of the rows.
- **The benchmark's growth line** is priced as Labs prices an asset's (`growth_line`: native
  levels, gaps bridged, FX on or before each date), on the growth series' dates, so it lines up
  with the mix's. It is None, with a reason, when the benchmark starts after the period does:
  starting it later on its own base would put it on a different scale from the mix's.
- **The drawdown chart** is the mix's only, over the requested growth period, on Labs' own growth
  line, so it lines up date for date with the chart above it, including LB-9's members and Max's
  joins. Its points are None on the dates a member's return is NULL, so the line breaks where a
  move was lost. Measuring it on the gap-excluded returns instead would let it drift away from
  the growth line after each gap.
"""

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import numpy as np
from portfolio.benchmark.base import Benchmark, BenchmarkUnavailable, unavailable_reason
from portfolio.eur_returns.calculator import traded_dates
from portfolio.labs.calculator import (
    AssetInput,
    AssetSeries,
    BacktestResult,
    GrowthSeries,
    Period,
    Rebalance,
    Unavailable,
    build_series,
    growth_line,
    rebalance_dates,
)
from portfolio.risk.relative import (
    BenchmarkReturns,
    RelativeFigures,
    benchmark_too_short,
    relative_to,
)
from portfolio.risk.risk_free import RatePoint
from portfolio.risk.single_series import (
    calmar_figure,
    drawdown_figures,
    return_figures,
    tail_figures,
    weekly_figures,
    weekly_figures_without_rf,
)
from portfolio.risk.types import Frequency, ReturnSeries, RiskFigure, Window
from portfolio.risk.weekly import friday_on_or_before, to_weekly
from portfolio.risk.windows import StandardWindow, standard_windows, years_before

LABEL = "buy & hold (drifting)"
_REBALANCED_LABELS = {
    Rebalance.MONTHLY: "rebalanced monthly",
    Rebalance.QUARTERLY: "rebalanced quarterly",
    Rebalance.YEARLY: "rebalanced yearly",
}
NO_OVERLAP = "the assets' histories don't overlap"

# A risk-free return starting on a date uses the rate published on or before it, so the fetch
# starts early enough to find one across a long holiday closure.
_RF_LOOKBACK = timedelta(days=10)
_YEARS = {StandardWindow.Y1: 1, StandardWindow.Y3: 3, StandardWindow.Y5: 5, StandardWindow.Y10: 10}


@dataclass(frozen=True)
class RiskFree:
    rates: Sequence[RatePoint]
    first_published: date  # the series' own first date, for R4's rf_partial


@dataclass(frozen=True)
class RiskFreeMissing:
    reason: str  # what greys the excess-return figures


@dataclass(frozen=True)
class RiskFreeStatus:
    available: bool
    reason: str | None  # why not, when it isn't
    first_date: date | None  # the series' first published date, when one was fetched


@dataclass(frozen=True)
class WindowRisk:
    """One window of one row. Uncovered: `reason` says why, and every figure is None. Covered:
    each figure is a RiskFigure, greyed with its own reason where it must be (R9)."""

    start: date | None  # None only for Max when the histories don't overlap
    end: date
    covered: bool
    reason: str | None = None
    cumulative_return: RiskFigure | None = None
    cagr: RiskFigure | None = None
    volatility: RiskFigure | None = None
    downside_deviation: RiskFigure | None = None
    sharpe: RiskFigure | None = None
    sortino: RiskFigure | None = None
    calmar: RiskFigure | None = None
    max_drawdown: RiskFigure | None = None
    peak_date: date | None = None
    trough_date: date | None = None
    recovery_date: date | None = None
    max_days_under_water: int | None = None
    var_95: RiskFigure | None = None
    cvar_95: RiskFigure | None = None
    var_99: RiskFigure | None = None
    cvar_99: RiskFigure | None = None
    relative: RelativeFigures | None = None  # None exactly when the window isn't covered


@dataclass(frozen=True)
class BenchmarkStatus:
    ticker: str
    available: bool
    reason: str | None  # why not, when it isn't
    first_date: date | None  # its first day, when it was fetched
    growth: list[Decimal] | None  # one value per growth series date, from 0
    growth_reason: str | None  # why there's no line, when there isn't


@dataclass(frozen=True)
class RowRisk:
    ticker: str | None  # None for the mix
    windows: dict[StandardWindow, WindowRisk]


@dataclass(frozen=True)
class DrawdownSeries:
    period: Period
    dates: list[date]  # the growth series' own dates
    values: list[float | None]  # None on a member's gap date


@dataclass(frozen=True)
class BacktestRisk:
    label: str
    end_date: date
    common_start: date | None  # None when the histories don't overlap
    limited_by: list[str]  # the asset(s) whose first day is the common start
    risk_free: RiskFreeStatus
    benchmark: BenchmarkStatus
    mix: RowRisk
    assets: list[RowRisk]  # available assets, in input order
    drawdown: DrawdownSeries | None  # None when the mix has no growth line


def label_for(rebalance: Rebalance) -> str:
    """How the risk table names the mix it measured (LF-2)."""
    return _REBALANCED_LABELS.get(rebalance, LABEL)


def risk_free_span(result: BacktestResult) -> tuple[date, date] | None:
    """The range of risk-free rates compute_backtest_risk needs for `result`: from just before
    the common start to the end. None when no window can be covered."""
    if result.end_date is None or not result.assets:
        return None
    common_start = max(row.periods[Period.MAX].start for row in result.assets)
    if common_start >= result.end_date:
        return None
    return common_start - _RF_LOOKBACK, result.end_date


def compute_backtest_risk(
    assets: Sequence[AssetInput],
    risk_free: RiskFree | RiskFreeMissing,
    growth: GrowthSeries | None,
    benchmark: Benchmark | BenchmarkUnavailable,
    rebalance: Rebalance = Rebalance.NONE,
) -> BacktestRisk | None:
    """The risk table for the assets compute_backtest was given, measured against
    `benchmark`, and the drawdown of its `growth` series. `rebalance` must be what
    compute_backtest was given, so the mix here is the mix there. None when no asset is
    available, as compute_backtest has no figures then."""
    series = [s for s in map(build_series, assets) if not isinstance(s, Unavailable)]
    if not series:
        return None

    total = sum(s.weight for s in series)
    weights = {s.ticker: float(s.weight / total) for s in series}
    trading = {a.ticker: traded_dates(a.prices) for a in assets}
    end = min(s.dates[-1] for s in series)
    common_start = max(s.dates[0] for s in series)
    limited_by = [s.ticker for s in series if s.dates[0] == common_start]
    overlap = common_start < end
    used = _usable(risk_free, common_start)
    if isinstance(benchmark, BenchmarkUnavailable):
        against: BenchmarkReturns | str = unavailable_reason(benchmark)
    else:
        against = BenchmarkReturns(benchmark.first_date, benchmark.weekly)
    windows = _windows(end, common_start if overlap else None)
    if overlap:
        uncovered = f"limited by {', '.join(limited_by)} (history from {common_start.isoformat()})"
    else:
        uncovered = NO_OVERLAP

    def row(ticker, series_for, days, nonsync):
        """series_for(window) gives the row's (daily, weekly) series for one window."""
        out = {}
        for label, start, window in windows:
            if window is None or window.start < common_start:
                out[label] = WindowRisk(start=start, end=end, covered=False, reason=uncovered)
            else:
                daily, weekly = series_for(window)
                relative = relative_to(weekly, window, against)
                out[label] = _measure(daily, weekly, window, used, days, nonsync, relative)
        return RowRisk(ticker=ticker, windows=out)

    levels = {s.ticker: _EurLevels(s) for s in series}

    def mix_series(window: Window) -> tuple[ReturnSeries, ReturnSeries]:
        daily = _mix_daily(series, levels, weights, window, rebalance)
        week_start = friday_on_or_before(window.start)
        if week_start == window.start or week_start < common_start:
            return daily, to_weekly(daily)
        bought_on_friday = Window(window.label, week_start, window.end)
        weekly = _mix_daily(series, levels, weights, bought_on_friday, rebalance, window.start)
        return daily, to_weekly(weekly)

    mix = row(
        None,
        mix_series,
        [trading[s.ticker] for s in series],
        any(s.fx is not None for s in series),
    )
    asset_rows = []
    for s in series:
        # An asset's own series is the same in every window; only the mix is re-based.
        own = _with_weekly(_asset_daily(s))
        asset_rows.append(
            row(s.ticker, lambda _window, own=own: own, [trading[s.ticker]], s.fx is not None)
        )

    return BacktestRisk(
        label=label_for(rebalance),
        end_date=end,
        common_start=common_start if overlap else None,
        limited_by=limited_by if overlap else [],
        risk_free=RiskFreeStatus(
            available=isinstance(used, RiskFree),
            reason=used.reason if isinstance(used, RiskFreeMissing) else None,
            first_date=risk_free.first_published if isinstance(risk_free, RiskFree) else None,
        ),
        benchmark=_benchmark_status(benchmark, growth),
        mix=mix,
        assets=asset_rows,
        drawdown=_drawdown_series(growth, series),
    )


def _usable(
    risk_free: RiskFree | RiskFreeMissing, common_start: date
) -> RiskFree | RiskFreeMissing:
    """A fetched series is usable when it has a rate on or before the first day any window
    needs one, or that day is before the series began (R4's rf = 0). Otherwise data-store's rates
    stopped before the window, and risk_free_returns would refuse to forward-fill from nothing."""
    if isinstance(risk_free, RiskFreeMissing) or common_start < risk_free.first_published:
        return risk_free
    if any(point.date <= common_start for point in risk_free.rates):
        return risk_free
    return RiskFreeMissing(f"no risk-free rate on or before {common_start.isoformat()}")


def _windows(
    end: date, common_start: date | None
) -> list[tuple[StandardWindow, date | None, Window | None]]:
    """(label, start, window) for every standard window. The window is None only when the
    histories don't overlap, so there is no Max to build."""
    if common_start is not None:
        return [(w.label, w.start, w) for w in standard_windows(end, common_start)]
    return [
        (label, None if label is StandardWindow.MAX else years_before(end, _YEARS[label]), None)
        for label in StandardWindow
    ]


def _with_weekly(daily: ReturnSeries) -> tuple[ReturnSeries, ReturnSeries]:
    return daily, to_weekly(daily)


def _measure(
    daily: ReturnSeries,
    weekly: ReturnSeries,
    window: Window,
    risk_free: RiskFree | RiskFreeMissing,
    trading_days: Sequence[AbstractSet[date]],
    nonsync: bool,
    relative: RelativeFigures,
) -> WindowRisk:
    returns = return_figures(daily, window)
    drawdown = drawdown_figures(daily, window)
    if isinstance(risk_free, RiskFree):
        ratios = weekly_figures(weekly, window, risk_free.rates, risk_free.first_published)
    else:
        ratios = weekly_figures_without_rf(weekly, window, risk_free.reason)
    tail = tail_figures(daily, window, trading_days, nonsync)
    return WindowRisk(
        start=window.start,
        end=window.end,
        covered=True,
        cumulative_return=returns.cumulative_return,
        cagr=returns.cagr,
        volatility=ratios.volatility,
        downside_deviation=ratios.downside_deviation,
        sharpe=ratios.sharpe,
        sortino=ratios.sortino,
        calmar=calmar_figure(returns.cagr, drawdown.max_drawdown),
        max_drawdown=drawdown.max_drawdown,
        peak_date=drawdown.peak_date,
        trough_date=drawdown.trough_date,
        recovery_date=drawdown.recovery_date,
        max_days_under_water=drawdown.max_days_under_water,
        var_95=tail.var_95,
        cvar_95=tail.cvar_95,
        var_99=tail.var_99,
        cvar_99=tail.cvar_99,
        relative=relative,
    )


def _benchmark_status(
    benchmark: Benchmark | BenchmarkUnavailable, growth: GrowthSeries | None
) -> BenchmarkStatus:
    if isinstance(benchmark, BenchmarkUnavailable):
        reason = unavailable_reason(benchmark)
        return BenchmarkStatus(benchmark.ticker, False, benchmark.reason, None, None, reason)
    line, reason = None, None
    if growth is not None:
        if benchmark.first_date > growth.dates[0]:
            reason = benchmark_too_short(benchmark.first_date)
        else:
            fetched = benchmark.fetched
            asset = AssetInput(benchmark.ticker, Decimal("1"), fetched.prices, fetched.fx)
            line = growth_line(asset, growth.dates)
    return BenchmarkStatus(benchmark.ticker, True, None, benchmark.first_date, line, reason)


class _EurLevels:
    """An asset's EUR level on any date from its anchor on, as floats: its native index and its
    FX rate, each the latest on or before the date, as labs/calculator.py prices it."""

    def __init__(self, s: AssetSeries):
        self._days = np.array([d.toordinal() for d in s.dates])
        self._native = np.array([float(v) for v in s.native])
        if s.fx is None:
            self._fx_days = self._fx = None
        else:
            self._fx_days = np.array([d.toordinal() for d in s.fx.dates])
            self._fx = np.array([float(v) for v in s.fx.rates])

    def on(self, days: np.ndarray) -> np.ndarray:
        native = self._native[np.searchsorted(self._days, days, side="right") - 1]
        if self._fx is None:
            return native
        return native / self._fx[np.searchsorted(self._fx_days, days, side="right") - 1]


def _mix_daily(
    series: Sequence[AssetSeries],
    levels: Mapping[str, _EurLevels],
    weights: Mapping[str, float],
    window: Window,
    rebalance: Rebalance,
    schedule_start: date | None = None,
) -> ReturnSeries:
    """The mix bought on the window's start, held, and split again on each of the calculator's
    rebalance dates, as daily returns on the union calendar. Each segment is weighted from its
    own entry and scaled by the value the one before it ended on.

    `schedule_start` is the start the rebalance dates are counted from, when it isn't the
    window's: the weekly series is bought on the Friday before the daily one, but rebalances on
    the same days, so a month-end between that Friday and the window's start isn't one."""
    days = sorted({d for s in series for d in s.dates if window.start < d <= window.end})
    points = np.array([window.start.toordinal(), *(d.toordinal() for d in days)])
    level = {s.ticker: levels[s.ticker].on(points) for s in series}
    # points[0] is the start, so day k of `days` is point k + 1.
    position = {day: k + 1 for k, day in enumerate(days)}
    entries = [
        0,
        *(
            position[d]
            for d in rebalance_dates(days, schedule_start or window.start, window.end, rebalance)
        ),
    ]
    value = np.zeros(len(points))
    base = 1.0
    for lo, hi in zip(entries, [*entries[1:], len(points) - 1]):
        segment = np.zeros(hi - lo + 1)
        for s in series:
            held = level[s.ticker][lo : hi + 1]
            segment += weights[s.ticker] * held / held[0]
        value[lo : hi + 1] = base * segment
        base = value[hi]
    returns = value[1:] / value[:-1] - 1.0
    gaps = {d for s in series for d in s.gap_dates}
    values = tuple(None if d in gaps else float(r) for d, r in zip(days, returns))
    return ReturnSeries(Frequency.DAILY, window.start, tuple(days), values)


def _asset_daily(s: AssetSeries) -> ReturnSeries:
    """The asset's own r_eur, NULLs kept: spec stream 1."""
    r = s.returns
    return ReturnSeries(
        Frequency.DAILY,
        r.anchor,
        tuple(r.dates),
        tuple(None if v is None else float(v) for v in r.r_eur),
    )


def _drawdown_series(
    growth: GrowthSeries | None, series: Sequence[AssetSeries]
) -> DrawdownSeries | None:
    if growth is None or growth.mix is None:
        return None
    members = {ticker for ticker, line in growth.assets.items() if line is not None}
    gaps = {d for s in series if s.ticker in members for d in s.gap_dates}
    levels = [1.0 + float(g) for g in growth.mix]
    bridged = ReturnSeries(
        Frequency.DAILY,
        growth.dates[0],
        tuple(growth.dates[1:]),
        tuple(after / before - 1.0 for before, after in zip(levels, levels[1:])),
    )
    window = Window(growth.period, growth.dates[0], growth.dates[-1])
    points = drawdown_figures(bridged, window).series
    return DrawdownSeries(
        period=growth.period,
        dates=[d for d, _ in points],
        values=[None if d in gaps else v for d, v in points],
    )
