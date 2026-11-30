"""Builders for `portfolio`'s response shapes, so a world states its few made-up figures and the
rest of each response follows from them.

Every route's full response is built, not only the fields `agent`'s tools read, and a unit test
validates each world against `portfolio`'s own response models: a world can't drift from the
real API without failing it. Money is a string in two decimals, as `portfolio` serializes a
`Decimal`; returns and risk are fractions (0.1 is 10%).
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

_CENT = Decimal("0.01")
_PCT = Decimal("0.0001")
WINDOW_LABELS = ("1Y", "3Y", "5Y", "10Y", "Max")
_WINDOW_YEARS = {"1Y": 1, "3Y": 3, "5Y": 5, "10Y": 10}
_FIGURES = (
    "cumulative_return",
    "cagr",
    "volatility",
    "downside_deviation",
    "sharpe",
    "sortino",
    "max_drawdown",
    "calmar",
    "var_95",
    "cvar_95",
    "var_99",
    "cvar_99",
)
_RELATIVE = ("beta", "correlation", "tracking_error", "information_ratio")


def money(value: Decimal | int | str) -> str:
    return format(Decimal(value).quantize(_CENT, ROUND_HALF_EVEN), "f")


def fraction(value: Decimal) -> str:
    return format(value.quantize(_PCT, ROUND_HALF_EVEN), "f")


@dataclass(frozen=True)
class Position:
    """One made-up holding, in one account, in EUR."""

    ticker: str
    account: str
    quantity: Decimal
    cost_eur: Decimal
    # None: not priced yet (e.g. an instrument portfolio can't map to a tracked ticker).
    value_eur: Decimal | None
    dividends_eur: Decimal = Decimal(0)


def holdings(positions: list[Position], price_date: date) -> dict[str, Any]:
    rows = [_holding(p, price_date) for p in positions]
    if not positions:
        return {"holdings": [], "totals": None}
    priced = [p for p in positions if p.value_eur is not None]
    value = sum((p.value_eur for p in priced), Decimal(0))
    cost = sum((p.cost_eur for p in priced), Decimal(0))
    dividends = sum((p.dividends_eur for p in priced), Decimal(0))
    total = value - cost + dividends
    return {
        "holdings": rows,
        "totals": {
            "price_date": price_date.isoformat(),
            "market_value_eur": money(value),
            "cost_basis_eur": money(cost),
            "dividends_received_eur": money(dividends),
            "total_return_eur": money(total),
            "total_return_pct": fraction(total / cost) if cost else None,
        },
    }


def _holding(p: Position, price_date: date) -> dict[str, Any]:
    priced = p.value_eur is not None
    unrealized = None if p.value_eur is None else p.value_eur - p.cost_eur
    total = None if unrealized is None else unrealized + p.dividends_eur
    average_cost = p.cost_eur / p.quantity

    def opt_money(v: Decimal | None) -> str | None:
        return None if v is None else money(v)

    return {
        "canonical_ticker": p.ticker,
        "quantity": format(p.quantity, "f"),
        "average_cost_eur": money(average_cost),
        "cost_basis_eur": money(p.cost_eur),
        "native_currency": "EUR",
        "mixed_currency": False,
        "average_cost_native": money(average_cost),
        "market_value_native": opt_money(p.value_eur),
        "priced": priced,
        "price_date": price_date.isoformat() if priced else None,
        "market_value_eur": opt_money(p.value_eur),
        "unrealized_return_eur": opt_money(unrealized),
        "unrealized_return_pct": None if unrealized is None else fraction(unrealized / p.cost_eur),
        "dividends_received_eur": money(p.dividends_eur) if priced else None,
        "total_return_eur": opt_money(total),
        "total_return_pct": None if total is None else fraction(total / p.cost_eur),
        "accounts": [
            {
                "account_label": p.account,
                "quantity": format(p.quantity, "f"),
                "native_currency": "EUR",
                "average_cost_native": money(average_cost),
                "cost_basis_eur": money(p.cost_eur),
                "market_value_native": opt_money(p.value_eur),
                "market_value_eur": opt_money(p.value_eur),
                "unrealized_return_eur": opt_money(unrealized),
            }
        ],
    }


def month_ends(start: date, end: date) -> list[date]:
    """The last day of each month from `start`'s month to `end`, with `end` itself last."""
    days = []
    year, month = start.year, start.month
    while True:
        first_of_next = date(year + month // 12, month % 12 + 1, 1)
        last = first_of_next - timedelta(days=1)
        if last >= end:
            days.append(end)
            return days
        if last >= start:
            days.append(last)
        year, month = first_of_next.year, first_of_next.month


def returns(
    start: date, end: date, cost_eur: Decimal, value_eur: Decimal, dividends_eur: Decimal
) -> dict[str, Any]:
    """A month-end value series that moves in a straight line from cost to today's value. Only
    its endpoints are figures a case should quote: the points between are filler."""
    days = month_ends(start, end)
    series = []
    for i, day in enumerate(days):
        share = Decimal(i) / Decimal(max(len(days) - 1, 1))
        value = cost_eur + (value_eur - cost_eur) * share
        dividends = dividends_eur * share
        total = value - cost_eur + dividends
        series.append(
            {
                "price_date": day.isoformat(),
                "market_value_eur": money(value),
                "cost_basis_eur": money(cost_eur),
                "dividends_received_eur": money(dividends),
                "total_return_eur": money(total),
                "total_return_pct": fraction(total / cost_eur),
            }
        )
    return {"series": series}


def twr(
    start: date, end: date, growth: Decimal, excluded: list[tuple[str, str]] = ()
) -> dict[str, Any]:
    """A month-end TWR series from 1 to `growth`. `excluded` is (ticker, status) pairs."""
    days = month_ends(start, end)
    points = []
    previous = Decimal(1)
    for i, day in enumerate(days):
        share = Decimal(i) / Decimal(max(len(days) - 1, 1))
        level = Decimal(1) + (growth - 1) * share
        points.append(
            {
                "price_date": day.isoformat(),
                "twr_return": None if i == 0 else fraction(level / previous - 1),
                "twr_growth": fraction(level),
            }
        )
        previous = level
    return {
        "base_date": start.isoformat() if days else None,
        "points": points,
        "n_gaps": 0,
        "n_excluded": len(excluded),
        "excluded": [_excluded(ticker, status) for ticker, status in excluded],
    }


def empty_twr() -> dict[str, Any]:
    return {"base_date": None, "points": [], "n_gaps": 0, "n_excluded": 0, "excluded": []}


def _excluded(ticker: str, status: str) -> dict[str, Any]:
    reasons = {
        "not_tracked": "not tracked by data-store",
        "no_history": "no price history",
        "no_fx_rate": "no FX rate",
        "failed": "couldn't be read",
    }
    return {"ticker": ticker, "status": status, "reason": reasons[status]}


def _figure(
    value: float | None, start: date, end: date, n_obs: int, reason: str | None = None
) -> dict[str, Any]:
    return {
        "value": value,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "frequency": "daily",
        "q": 252.0,
        "n_obs": n_obs,
        "n_gaps": 0,
        "flags": [],
        "reason": None if value is not None else (reason or "window not covered"),
        "standard_error": None,
    }


def ex_post(
    base: date,
    end: date,
    covered: dict[str, dict[str, float]],
    excluded: list[tuple[str, str]] = (),
    benchmark: str = "BENCH",
) -> dict[str, Any]:
    """Ex-post risk with the five standard windows. `covered` maps a window label to its figures
    (any of the 12 risk figures and 4 relative ones; a missing one is greyed). A window not in
    `covered` is uncovered, every figure greyed."""
    windows = []
    for label in WINDOW_LABELS:
        years = _WINDOW_YEARS.get(label)
        start = base if years is None else max(base, date(end.year - years, end.month, end.day))
        figures = covered.get(label)
        n_obs = 0 if figures is None else max((end - start).days * 5 // 7, 1)
        values = figures or {}

        def fig(name: str) -> dict[str, Any]:
            return _figure(values.get(name), start, end, n_obs)

        windows.append(
            {
                "label": label,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "covered": figures is not None,
                **{name: fig(name) for name in _FIGURES},
                "peak_date": None,
                "trough_date": None,
                "recovery_date": None,
                "max_days_under_water": None,
                "relative": {name: fig(name) for name in _RELATIVE},
            }
        )
    return {
        "label": "ex-post · invested assets",
        "base_date": base.isoformat(),
        "end_date": end.isoformat(),
        "rf_available": True,
        "benchmark": {
            "ticker": benchmark,
            "available": True,
            "reason": None,
            "first_date": base.isoformat(),
        },
        "windows": windows,
        "n_excluded": len(excluded),
        "excluded": [_excluded(ticker, status) for ticker, status in excluded],
        # Charts, which the tools leave out; present but empty, as portfolio sends them whenever
        # there are windows.
        "rolling": {"window": "1Y", "step": "monthly", "volatility": [], "sharpe": []},
        "regimes": {
            "available": False,
            "reason": "no regimes loaded",
            "total_loaded": 0,
            "rows": [],
        },
    }


def empty_ex_post() -> dict[str, Any]:
    return {
        "label": "ex-post · invested assets",
        "base_date": None,
        "end_date": None,
        "rf_available": True,
        "benchmark": {
            "ticker": "BENCH",
            "available": False,
            "reason": "not fetched: nothing to measure",
            "first_date": None,
        },
        "windows": [],
        "n_excluded": 0,
        "excluded": [],
        "rolling": None,
        "regimes": None,
    }
