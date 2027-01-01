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


# --- slice 2 (PD-31): the holdings mix and the routes that take a mix ---
#
# A mix-based route answers for the mix it's sent, as portfolio does: built from a table of
# made-up instruments (`Instrument`), so a case on the Labs page with its own mix gets figures
# for that mix, and ex-ante gets them for the window asked. A ticker not in the table answers as
# portfolio answers one data-store doesn't track.

BACKTEST_PERIODS = ("1M", "3M", "6M", "1Y", "2Y", "5Y", "Max")
_PERIOD_DAYS = {"1M": 30, "3M": 91, "6M": 182, "1Y": 365, "2Y": 730, "5Y": 1826}
# How each window's figures differ from the 3Y ones: made up, so windows answer differently.
_WINDOW_FACTOR = {"1Y": 1.08, "3Y": 1.0, "5Y": 0.96, "10Y": 0.93, "Max": 0.95}
# The correlation every pair of instruments is given.
_RHO = 0.6
_DIMENSIONS = {
    "currency": "listing currency of holdings",
    "trading_currency": "trading currency of positions",
    "sector": "sector",
    "country": "country",
    "asset_class": "asset class",
}
_COVERAGE = ("look_through", "direct_matched", "direct_unmatched", "commodity", "unmapped")
_TOP_SHARES = (1, 5, 10)
_TOP_NAMES = 25


@dataclass(frozen=True)
class Line:
    """One line of a fund's holdings file, or a stock's own description."""

    issuer: str
    sector: str
    country: str
    weight: Decimal = Decimal(1)
    asset_class: str = "Equity"
    currency: str = "USD"


@dataclass(frozen=True)
class Instrument:
    """A made-up tracked instrument: a fund (`lines`, its holdings file) or a stock (`own`)."""

    volatility: float
    cagr: float
    # Its return over each backtest period, as a fraction.
    returns: dict[str, str]
    first_date: date
    lines: tuple[Line, ...] = ()
    own: Line | None = None
    trading_currency: str = "EUR"
    # A fund the look-through can't break down, with portfolio's note why ("no holdings
    # snapshot"): it's unmapped, one `unmapped: <ticker>` bucket in each dimension.
    unmapped_note: str | None = None


def holdings_mix(positions: list[Position]) -> dict[str, Any]:
    """portfolio's holdings mix: each priced holding at its share of the priced value, heaviest
    first; an unpriced one left out."""
    priced = [p for p in positions if p.value_eur is not None and p.value_eur > 0]
    total = sum((p.value_eur for p in priced), Decimal(0))
    assets = sorted(
        (
            {
                "ticker": p.ticker,
                "weight": fraction(p.value_eur / total),
                "market_value_eur": money(p.value_eur),
            }
            for p in priced
        ),
        key=lambda a: (-Decimal(a["weight"]), a["ticker"]),
    )
    excluded = [
        {"ticker": p.ticker, "reason": "unpriced"} for p in positions if p.value_eur is None
    ]
    return {"assets": assets, "excluded": excluded}


def _weights(body: dict[str, Any], instruments: dict[str, Instrument]) -> dict[str, Decimal]:
    """The tracked assets of a mix, their weights normalised over each other, as portfolio
    does."""
    tracked = {
        a["ticker"]: Decimal(str(a["weight"])) for a in body["assets"] if a["ticker"] in instruments
    }
    total = sum(tracked.values(), Decimal(0))
    return {t: w / total for t, w in tracked.items()} if total else {}


def _statuses(body: dict[str, Any], instruments: dict[str, Instrument]) -> list[dict[str, Any]]:
    return [
        (
            {"ticker": a["ticker"], "status": "included", "reason": None}
            if a["ticker"] in instruments
            else {"ticker": a["ticker"], "status": "not_tracked", "reason": "not tracked"}
        )
        for a in body["assets"]
    ]


def _years_before(end: date, years: int) -> date:
    return date(end.year - years, end.month, min(end.day, 28))


def ex_ante(body: dict[str, Any], instruments: dict[str, Instrument], end: date) -> dict[str, Any]:
    """Ex-ante risk for the mix held at constant weights over the window asked."""
    weights = _weights(body, instruments)
    label = body.get("window", "3Y")
    benchmark = {"ticker": "BENCH", "available": True, "reason": None, "first_date": "2010-01-04"}
    base = {
        "label": "ex-ante · constant weights",
        "currency": "eur",
        "rf_available": True,
        "benchmark": benchmark,
        "statuses": _statuses(body, instruments),
        "correlation": None,
        "rolling": None,
        "rolling_correlation": None,
        "fx_decomposition": None,
        "regimes": None,
    }
    if not weights:
        return {
            **base,
            "window": None,
            "sigma_p": None,
            "diversification_ratio": None,
            "effective_n": None,
            "holdings": None,
            "constant_weight": None,
        }
    years = _WINDOW_YEARS.get(label)
    first = max(instruments[t].first_date for t in weights)
    requested = min(instruments[t].first_date for t in weights) if years is None else None
    requested = requested or _years_before(end, years)
    start = max(requested, first)
    limited_by = sorted(t for t in weights if instruments[t].first_date > requested)
    factor = _WINDOW_FACTOR[label]
    vols = {t: instruments[t].volatility * factor for t in weights}
    w = {t: float(weights[t]) for t in weights}
    weighted = {t: w[t] * vols[t] for t in w}
    total = sum(weighted.values())
    variance = sum(
        weighted[a] * weighted[b] * (1.0 if a == b else _RHO) for a in weighted for b in weighted
    )
    sigma = variance**0.5
    weeks = max((end - start).days // 7, 1)

    def figure(value: float | None) -> dict[str, Any]:
        out = _figure(None if value is None else round(value, 4), start, end, weeks)
        return {**out, "frequency": "weekly", "q": 52.0}

    holdings = []
    for t in sorted(w, key=lambda t: (-w[t], t)):
        mcr = (vols[t] * (weighted[t] + _RHO * (total - weighted[t]))) / sigma
        cr = w[t] * mcr
        holdings.append(
            {
                "ticker": t,
                "weight": round(w[t], 4),
                "volatility": round(vols[t], 4),
                "mcr": round(mcr, 4),
                "cr": round(cr, 4),
                "pcr": round(cr / sigma, 4),
                "corr_with_portfolio": round(mcr / vols[t], 4),
            }
        )
    cagr = sum(w[t] * instruments[t].cagr for t in w) * factor
    span = (end - start).days / 365.25
    series = {name: figure(None) for name in _FIGURES}
    series.update(
        {
            "cumulative_return": figure((1 + cagr) ** span - 1),
            "cagr": figure(cagr),
            "volatility": figure(sigma),
            "sharpe": figure((cagr - 0.02) / sigma),
            "max_drawdown": figure(-2.2 * sigma),
            "peak_date": None,
            "trough_date": None,
            "recovery_date": None,
            "max_days_under_water": None,
        }
    )
    return {
        **base,
        "window": {
            "label": label,
            "requested_start": requested.isoformat(),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "limited_by": limited_by,
        },
        "sigma_p": figure(sigma),
        "diversification_ratio": figure(total / sigma),
        "effective_n": round(1 / sum(x * x for x in w.values()), 4),
        "holdings": holdings,
        "constant_weight": series,
    }


def _concentration(weights: list[Decimal]) -> dict[str, Any]:
    ordered = sorted(weights, reverse=True)
    known = sum(ordered, Decimal(0))
    herfindahl = sum(((x / known) ** 2 for x in ordered), Decimal(0)) if known else None
    return {
        "top_shares": {str(n): fraction(sum(ordered[:n], Decimal(0))) for n in _TOP_SHARES},
        "known_share": fraction(known),
        "herfindahl": None if herfindahl is None else fraction(herfindahl),
        "effective_n": None if not herfindahl else fraction(1 / herfindahl),
        "reason": None,
    }


def _merged(rows: list[tuple[str, Decimal]], label: str, weight: Decimal):
    sums = dict(rows)
    sums[label] = sums.get(label, Decimal(0)) + weight
    return sorted(sums.items(), key=lambda kv: (-kv[1], kv[0]))


def look_through(
    body: dict[str, Any], instruments: dict[str, Instrument], as_of: date
) -> dict[str, Any]:
    """Each fund of the mix looked through to its lines, each stock held directly, and a fund
    with no holdings file unmapped."""
    weights = _weights(body, instruments)
    assets, snapshots = [], []
    coverage = dict.fromkeys(_COVERAGE, Decimal(0))
    # (line, the asset's weight in the mix, the held ticker, its trading currency)
    parts: list[tuple[Line, Decimal, str, str]] = []
    # (the held ticker, its weight, its trading currency)
    unmapped: list[tuple[str, Decimal, str]] = []
    for a in body["assets"]:
        ticker = a["ticker"]
        instrument = instruments.get(ticker)
        if instrument is None:
            assets.append(
                {
                    "ticker": ticker,
                    "status": "not_tracked",
                    "reason": "not tracked",
                    "kind": None,
                    "weight": None,
                    "matched_in": None,
                    "note": None,
                }
            )
            continue
        weight = weights[ticker]
        note = None
        if instrument.unmapped_note is not None:
            kind, matched_in, note = "unmapped", None, instrument.unmapped_note
            coverage["unmapped"] += weight
            unmapped.append((ticker, weight, instrument.trading_currency))
        elif instrument.lines:
            kind, matched_in = "look_through", None
            coverage["look_through"] += weight
            snapshots.append(
                {
                    "ticker": ticker,
                    "fund_key": f"synthetic_{ticker.lower()}",
                    "as_of_date": (as_of - timedelta(days=7)).isoformat(),
                    "n_lines": len(instrument.lines),
                    "raw_weight_sum": "100.00",
                }
            )
            parts.extend(
                (line, weight * line.weight, ticker, instrument.trading_currency)
                for line in instrument.lines
            )
        else:
            assert instrument.own is not None
            kind = "direct"
            matched_in = next(
                (
                    t
                    for t in weights
                    if any(line.issuer == instrument.own.issuer for line in instruments[t].lines)
                ),
                None,
            )
            coverage["direct_unmatched" if matched_in is None else "direct_matched"] += weight
            parts.append((instrument.own, weight, ticker, instrument.trading_currency))
        assets.append(
            {
                "ticker": ticker,
                "status": "included",
                "reason": None,
                "kind": kind,
                "weight": fraction(weight),
                "matched_in": matched_in,
                "note": note,
            }
        )
    if not weights:
        return {"assets": assets, "exposures": None}

    def buckets(key) -> list[tuple[str, Decimal]]:
        sums: dict[str, Decimal] = {}
        for line, weight, _, trading in parts:
            label = trading if key == "trading_currency" else getattr(line, key)
            sums[label] = sums.get(label, Decimal(0)) + weight
        return sorted(sums.items(), key=lambda kv: (-kv[1], kv[0]))

    dimensions = {}
    for key, label in _DIMENSIONS.items():
        rows = buckets(key)
        if key == "trading_currency":
            # A held ticker's own currency is known even when it can't be looked through.
            for _, weight, trading in unmapped:
                rows = _merged(rows, trading, weight)
            opaque = []
        else:
            opaque = [(f"unmapped: {t}", w) for t, w, _ in unmapped]
        listed = [{"label": b, "weight": w, "kind": "known"} for b, w in rows] + [
            {"label": b, "weight": w, "kind": "unmapped"} for b, w in opaque
        ]
        listed.sort(key=lambda b: (-b["weight"], b["label"]))
        dimensions[key] = {
            "label": label,
            "buckets": [{**b, "weight": fraction(b["weight"])} for b in listed],
            # As portfolio does: measured over the known buckets, their share beside it.
            "concentration": _concentration([w for _, w in rows]),
        }
    names: dict[str, dict[str, Any]] = {}
    for line, weight, ticker, _ in parts:
        name = names.setdefault(
            line.issuer,
            {"issuer": line.issuer, "location": line.country, "weight": Decimal(0), "sources": []},
        )
        name["weight"] += weight
        if ticker not in name["sources"]:
            name["sources"].append(ticker)
    ordered = sorted(names.values(), key=lambda n: (-n["weight"], n["issuer"]))
    return {
        "assets": assets,
        "exposures": {
            "snapshots": snapshots,
            "coverage": {k: fraction(v) for k, v in coverage.items()},
            "dimensions": dimensions,
            "names": {
                "top": [
                    {**n, "weight": fraction(n["weight"]), "sources": sorted(n["sources"])}
                    for n in ordered[:_TOP_NAMES]
                ],
                "n_names": len(ordered),
                "concentration": _concentration([n["weight"] for n in ordered]),
            },
        },
    }


# What rebalancing adds to the mix's return in this made-up world, so a case can tell a
# rebalanced backtest's figures from a buy-and-hold one's. Not a model of rebalancing.
_REBALANCE_SHIFT = {
    "none": Decimal("0"),
    "monthly": Decimal("0.0121"),
    "quarterly": Decimal("0.0087"),
    "yearly": Decimal("0.0043"),
}


def backtest(body: dict[str, Any], instruments: dict[str, Instrument], end: date) -> dict[str, Any]:
    """Each period's return for the mix and each tracked asset of it. The mix's is the weighted
    sum of its assets' that cover the period, re-weighted over them, as portfolio does, plus a
    fixed shift per rebalancing (`_REBALANCE_SHIFT`); each asset's own return is unchanged."""
    shift = _REBALANCE_SHIFT[body.get("rebalance", "none")]
    weights = _weights(body, instruments)
    statuses = _statuses(body, instruments)
    growth = {"period": body["period"], "dates": [], "mix": None, "assets": {}, "left_out": []}
    if not weights:
        return {
            "end_date": None,
            "mix": None,
            "assets": [],
            "growth": growth,
            "statuses": statuses,
            "risk": None,
            "rebalance": body.get("rebalance", "none"),
        }

    def start_of(period: str, ticker: str | None) -> date:
        if period == "Max":
            firsts = [instruments[t].first_date for t in weights]
            return max(firsts) if ticker is None else instruments[ticker].first_date
        return end - timedelta(days=_PERIOD_DAYS[period])

    def period(ticker: str, p: str) -> dict[str, Any]:
        start = start_of(p, ticker)
        covered = instruments[ticker].first_date <= start
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "covered": covered,
            "return_pct": instruments[ticker].returns[p] if covered else None,
            "gaps": 0,
            "left_out": [],
        }

    rows = [
        {
            "ticker": t,
            "weight": fraction(w),
            "periods": {p: period(t, p) for p in BACKTEST_PERIODS},
        }
        for t, w in weights.items()
    ]
    mix_periods = {}
    for p in BACKTEST_PERIODS:
        covering = {r["ticker"]: r["periods"][p] for r in rows if r["periods"][p]["covered"]}
        share = sum((weights[t] for t in covering), Decimal(0))
        value = (
            sum((weights[t] * Decimal(c["return_pct"]) for t, c in covering.items()), Decimal(0))
            / share
            + shift
            if share
            else None
        )
        mix_periods[p] = {
            "start": start_of(p, None).isoformat(),
            "end": end.isoformat(),
            "covered": value is not None,
            "return_pct": None if value is None else fraction(value),
            "gaps": 0,
            "left_out": sorted(t for t in weights if t not in covering),
        }
    return {
        "end_date": end.isoformat(),
        "mix": {"ticker": None, "weight": "1", "periods": mix_periods},
        "assets": rows,
        "growth": growth,
        "statuses": statuses,
        "risk": None,
        "rebalance": body.get("rebalance", "none"),
    }
