"""The Labs growth chart's data island and the periods that leave assets out."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from web.portfolio_client.base import (
    BACKTEST_PERIODS,
    BacktestBenchmark,
    BacktestGrowth,
    BacktestRow,
)

# Keep the editor's limit aligned with portfolio's request validation.
MAX_BACKTEST_ASSETS = 50


@dataclass(frozen=True)
class LeftOutRun:
    """Consecutive periods, `first` to `last` in BACKTEST_PERIODS order, whose mix figure leaves
    out the same `tickers` for not covering them."""

    first: str
    last: str
    tickers: tuple[str, ...]


def mix_left_out_runs(mix: BacktestRow) -> list[LeftOutRun]:
    """The mix's left-out assets as runs of periods, for one note each under the table.

    A run ends where the set changes, a period leaving nothing out included: the notes then say
    exactly which columns each applies to. A short history is usually left out of every period
    from some length up, so this is most often one run, e.g. 3M to 5Y.
    """
    runs: list[LeftOutRun] = []
    previous: tuple[str, ...] = ()
    for period in BACKTEST_PERIODS:
        tickers = mix.periods[period].left_out
        if tickers and tickers == previous:
            runs[-1] = LeftOutRun(runs[-1].first, period, tickers)
        elif tickers:
            runs.append(LeftOutRun(period, period, tickers))
        previous = tickers
    return runs


def chart_value(value: Decimal | float) -> float:
    """A growth fraction to six significant digits, about 30% shorter in JSON than portfolio's
    eight-place strings. Not fewer: the tooltip shows hundredths of a percent, which six digits
    keep exact up to a 10,000% growth."""
    return float(f"{value:.6g}")


def build_growth_payload(
    growth: BacktestGrowth,
    benchmark: BacktestBenchmark | None = None,
    names: Mapping[str, str] | None = None,
) -> dict:
    """The growth chart's data island (static/labs_chart.js). Assets are a list, so they keep
    the table's order; a line is None when it doesn't cover the period, and a point is None
    before a late asset's Max line starts, which Chart.js draws as no line.

    The benchmark's line (RK-14), when portfolio sent one, is priced like an asset's on the
    same dates. Without one, `reason` says why (its history starts after the period, or it is
    unavailable), for the note beside its disabled checkbox. None with no risk section.

    `names` is the page's {ticker: display_name} map (ticker_names.load_names). Each line carries
    its own `name` (UX-3), None when it has none, for the tooltip's "TICKER — Name": the island
    then holds only the names of lines it draws, and the script looks nothing up."""
    names = names or {}

    def line(values):
        return None if values is None else [None if v is None else chart_value(v) for v in values]

    return {
        "period": growth.period,
        "dates": [d.isoformat() for d in growth.dates],
        "mix": line(growth.mix),
        "assets": [
            {"ticker": ticker, "name": names.get(ticker), "values": line(values)}
            for ticker, values in growth.assets.items()
        ],
        # The page names these under the chart; the script doesn't read them.
        "left_out": list(growth.left_out),
        "benchmark": (
            None
            if benchmark is None
            else {
                "ticker": benchmark.ticker,
                "name": names.get(benchmark.ticker),
                "values": line(benchmark.growth),
                "reason": (
                    None
                    if benchmark.growth is not None
                    else benchmark.growth_reason or "not available"
                ),
            }
        ),
    }
