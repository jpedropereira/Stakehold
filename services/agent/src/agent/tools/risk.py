"""`get_risk`: how risky the portfolio is. One tool for ex-post risk (how the invested positions
have behaved) and ex-ante risk (how the current mix would have behaved over a window), since both
answer the same question (docs/tools-and-loop.md, "Few tools, one per question")."""

from typing import Any

import anyio
from agent.clients.portfolio import (
    ExAnteRisk,
    ExPostRisk,
    ExPostWindow,
    HoldingsMix,
    PortfolioClient,
    PortfolioError,
    RiskFigure,
    SeriesRisk,
    StandardWindow,
)
from agent.tools.base import ToolContext, ToolKind, ToolResult
from agent.tools.shaping import (
    ASSET_STATUS_DOC,
    EXCLUSION_CODES_DOC,
    MIX_EXCLUSION_DOC,
    NOT_MEASURED_DOC,
    NOTHING_MEASURABLE,
    UNITS,
    excluded,
    failure,
    fit,
    jsonable,
    left_out_of_mix,
    no_priced_holdings,
    not_included,
    percent,
    section_failure,
)
from pydantic import BaseModel, ConfigDict, Field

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
_HOLDING_COLUMNS = ("ticker", "weight", "volatility", "mcr", "pcr", "corr_with_portfolio")
# What portfolio sends as fractions, sent in percent (shaping.UNITS). The rest are ratios: Sharpe,
# Sortino, Calmar, beta, the correlations, the information and diversification ratios.
_PERCENT_FIGURES = frozenset(
    {
        "cumulative_return",
        "cagr",
        "volatility",
        "downside_deviation",
        "max_drawdown",
        "var_95",
        "cvar_95",
        "var_99",
        "cvar_99",
        "tracking_error",
    }
)
_PERCENT_HOLDING_COLUMNS = frozenset({"weight", "volatility", "mcr", "pcr"})
# Each section's own deadline. The runner cancels a tool past LoopPolicy.tool_timeout_seconds
# (20 s) and the tool then returns nothing, while a request to portfolio may take up to 25 s
# (settings.http_timeout_seconds). So a stalled section gives up first, with 5 s left to return
# the other one's figures. Fixed rather than read from the run, which keeps the tool protocol as
# it is; a turn already short of its wall-clock budget can still cancel the whole tool.
SECTION_TIMEOUT_SECONDS = 15.0


class RiskArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    window: StandardWindow = Field(
        default=StandardWindow.Y3,
        description=(
            "The window the current mix's ex-ante risk is measured over. Default: 3Y. Ex-post "
            "risk always covers every standard window."
        ),
    )


class GetRisk:
    name = "get_risk"
    description = (
        "How risky the portfolio is, in two sections. `ex_post`: how the invested positions have "
        "behaved, measured on their time-weighted returns. For each standard window (1Y, 3Y, 5Y, "
        "10Y, Max, all ending on `end_date`): return, CAGR, volatility, downside deviation, "
        "Sharpe, Sortino, max drawdown and its dates, Calmar, VaR and CVaR at 95% and 99%, and "
        "beta, correlation, tracking error and information ratio against the benchmark. "
        "`ex_ante`: the current holdings mix (each priced holding weighted by its market value) "
        "held at constant weights over `window`: its volatility, diversification ratio and "
        "effective number of holdings, the same return and risk figures, and per holding its "
        "weight, volatility, marginal contribution to risk (mcr), share of the portfolio's risk "
        "(pcr; negative for a hedge) and correlation with the portfolio. A section that couldn't "
        "be loaded has `error` and `message` in place of its figures. A figure with a null "
        "value couldn't be measured, and its `reason` says why; `flags` mark figures to treat "
        f"with care. {EXCLUSION_CODES_DOC} {ASSET_STATUS_DOC} {MIX_EXCLUSION_DOC} "
        f"{NOT_MEASURED_DOC}"
    )
    kind = ToolKind.READ
    input_model = RiskArgs

    def __init__(self, client: PortfolioClient) -> None:
        self._client = client

    async def run(self, ctx: ToolContext, args: BaseModel) -> ToolResult:
        assert isinstance(args, RiskArgs)
        got: dict[str, Any] = {}
        errors: dict[str, PortfolioError | TimeoutError] = {}
        unexpected: list[Exception] = []

        async def ex_post() -> None:
            try:
                with anyio.fail_after(SECTION_TIMEOUT_SECONDS):
                    got["ex_post"] = await self._client.get_ex_post_risk(ctx.token)
            except (PortfolioError, TimeoutError) as error:
                errors["ex_post"] = error
            except Exception as exc:  # re-raised below as itself, not as a task group's group
                unexpected.append(exc)

        async def ex_ante() -> None:
            # The mix is portfolio's, never the model's (docs/tools-and-loop.md, "Where a mix
            # comes from"). An empty one isn't sent: the route refuses it.
            try:
                with anyio.fail_after(SECTION_TIMEOUT_SECONDS):
                    mix = got["holdings_mix"] = await self._client.get_holdings_mix(ctx.token)
                    if mix.assets:
                        got["ex_ante"] = await self._client.get_ex_ante_risk(
                            ctx.token, mix=mix.mix(), window=args.window
                        )
            except (PortfolioError, TimeoutError) as error:
                errors["ex_ante"] = error
            except Exception as exc:
                unexpected.append(exc)

        async with anyio.create_task_group() as tg:
            tg.start_soon(ex_post)
            tg.start_soon(ex_ante)

        if unexpected:
            raise unexpected[0]
        # Each section stands alone: one that failed says so in its place and the other is kept,
        # so Pedro answers from what loaded and says what didn't. With nothing loaded, the tool
        # fails (docs/tools-and-loop.md, "Result shaping and size caps").
        if len(errors) == 2:
            return failure(errors["ex_post"])
        risk: ExPostRisk | None = got.get("ex_post")
        mix: HoldingsMix | None = got.get("holdings_mix")
        ante: ExAnteRisk | None = got.get("ex_ante")

        # Five windows of figures is far under the cap, and the rolling series, regime view,
        # correlation matrix and FX split (the large parts) are left out, since they're charts.
        # Only the ex-ante holdings table grows with the portfolio, so it's what gives way.
        ex_post_section = (
            section_failure(errors["ex_post"])
            if risk is None
            else {
                "base_date": jsonable(risk.base_date),
                "end_date": jsonable(risk.end_date),
                "rf_available": risk.rf_available,
                "benchmark": {k: jsonable(v) for k, v in risk.benchmark.model_dump().items()},
                "windows": [_window(w) for w in risk.windows],
                "n_excluded": risk.n_excluded,
                "excluded": excluded(risk.excluded),
            }
        )
        ex_ante_error = errors.get("ex_ante")
        rows = _holding_rows(ante)

        def build(n: int) -> dict[str, Any]:
            return {
                "ex_post": ex_post_section,
                "ex_ante": (
                    section_failure(ex_ante_error)
                    if ex_ante_error is not None
                    else _ex_ante(mix, ante, rows, n)
                ),
                "units": UNITS,
            }

        content, truncated = fit(build, len(rows), tool=self.name, untrusted_paths=())
        data = {
            "ex_post": None if risk is None else risk.model_dump(mode="json"),
            "holdings_mix": None if mix is None else mix.model_dump(mode="json"),
            "ex_ante": None if ante is None else ante.model_dump(mode="json"),
        }
        return ToolResult(content=content, data=data, truncated=truncated, partial=bool(errors))


def _ex_ante(
    mix: HoldingsMix, ante: ExAnteRisk | None, rows: list[list[Any]], n: int
) -> dict[str, Any]:
    if ante is None:
        return no_priced_holdings(mix)
    if ante.window is None or ante.constant_weight is None:
        return {
            "measured": False,
            "code": NOTHING_MEASURABLE,
            "not_included": not_included(ante.statuses),
            "left_out_of_mix": left_out_of_mix(mix),
        }
    window = ante.window
    return {
        "measured": True,
        "mix": "the current holdings, weighted by market value",
        "window": {
            "label": window.label,
            "requested_start": jsonable(window.requested_start),
            "start": jsonable(window.start),
            "end": jsonable(window.end),
            "limited_by": list(window.limited_by),
        },
        "rf_available": ante.rf_available,
        "volatility": _optional_figure(ante.sigma_p, in_percent=True),
        "diversification_ratio": _optional_figure(ante.diversification_ratio),
        "effective_n": ante.effective_n,
        "constant_weight": _series(ante.constant_weight),
        "holdings": {
            "columns": list(_HOLDING_COLUMNS),
            "rows": rows[:n],
            "omitted": len(rows) - min(n, len(rows)),
        },
        "not_included": not_included(ante.statuses),
        "left_out_of_mix": left_out_of_mix(mix),
    }


def _holding_rows(ante: ExAnteRisk | None) -> list[list[Any]]:
    if ante is None or not ante.holdings:
        return []
    # Heaviest first, so the lightest are the ones the cap drops.
    holdings = sorted(ante.holdings, key=lambda h: (-h.weight, h.ticker))
    return [
        [
            percent(getattr(h, c)) if c in _PERCENT_HOLDING_COLUMNS else getattr(h, c)
            for c in _HOLDING_COLUMNS
        ]
        for h in holdings
    ]


def _window(w: ExPostWindow) -> dict[str, Any]:
    return {
        "label": w.label,
        "start": jsonable(w.start),
        "end": jsonable(w.end),
        "covered": w.covered,
        **_series(w),
        "relative": {
            name: _figure(getattr(w.relative, name), in_percent=name in _PERCENT_FIGURES)
            for name in _RELATIVE
        },
    }


def _series(s: SeriesRisk) -> dict[str, Any]:
    return {
        "figures": {
            name: _figure(getattr(s, name), in_percent=name in _PERCENT_FIGURES)
            for name in _FIGURES
        },
        "drawdown": {
            "peak_date": jsonable(s.peak_date),
            "trough_date": jsonable(s.trough_date),
            "recovery_date": jsonable(s.recovery_date),
            "max_days_under_water": s.max_days_under_water,
        },
    }


def _optional_figure(f: RiskFigure | None, *, in_percent: bool = False) -> dict[str, Any] | None:
    return None if f is None else _figure(f, in_percent=in_percent)


def _figure(f: RiskFigure, *, in_percent: bool) -> dict[str, Any]:
    # Only what Pedro needs to describe the figure: empty flags and absent reasons are left out.
    # A standard error is in its figure's unit, so it's scaled with it.
    scale = percent if in_percent else _as_sent
    figure: dict[str, Any] = {"value": scale(f.value), "n_obs": f.n_obs}
    if f.flags:
        figure["flags"] = list(f.flags)
    if f.reason is not None:
        figure["reason"] = f.reason
    if f.standard_error is not None:
        figure["standard_error"] = scale(f.standard_error)
    return figure


def _as_sent(value: float | None) -> float | None:
    return value
