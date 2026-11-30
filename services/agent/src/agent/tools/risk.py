"""`get_risk`: how risky the portfolio is. Slice 1 reads ex-post risk only; slice 2 (PD-31) adds
ex-ante for the holdings mix to the same tool (docs/tools-and-loop.md, "The tools")."""

from typing import Any

from agent.clients.portfolio import (
    ExPostWindow,
    PortfolioClient,
    PortfolioError,
    RiskFigure,
)
from agent.tools.base import ToolContext, ToolKind, ToolResult
from agent.tools.shaping import EXCLUSION_CODES_DOC, UNITS, excluded, failure, jsonable
from pydantic import BaseModel, ConfigDict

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


class RiskArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GetRisk:
    name = "get_risk"
    description = (
        "How risky the portfolio has been, measured on the time-weighted returns of its invested "
        "positions. For each standard window (1Y, 3Y, 5Y, 10Y, Max, all ending on `end_date`): "
        "return, CAGR, volatility, downside deviation, Sharpe, Sortino, max drawdown and its "
        "dates, Calmar, VaR and CVaR at 95% and 99%, and beta, correlation, tracking error and "
        "information ratio against the benchmark. A figure with a null value couldn't be "
        "measured, and its `reason` says why; `flags` mark figures to treat with care. "
        f"{EXCLUSION_CODES_DOC}"
    )
    kind = ToolKind.READ
    input_model = RiskArgs

    def __init__(self, client: PortfolioClient) -> None:
        self._client = client

    async def run(self, ctx: ToolContext, args: BaseModel) -> ToolResult:
        try:
            risk = await self._client.get_ex_post_risk(ctx.token)
        except PortfolioError as error:
            return failure(error)

        # Five windows of figures is far under the cap, and the rolling series and regime view
        # (the large parts) are left out, since they're charts. The runner's backstop still
        # applies.
        content = {
            "base_date": jsonable(risk.base_date),
            "end_date": jsonable(risk.end_date),
            "rf_available": risk.rf_available,
            "benchmark": {k: jsonable(v) for k, v in risk.benchmark.model_dump().items()},
            "windows": [_window(w) for w in risk.windows],
            "n_excluded": risk.n_excluded,
            "excluded": excluded(risk.excluded),
            "units": UNITS,
        }
        return ToolResult(content=content, data=risk.model_dump(mode="json"))


def _window(w: ExPostWindow) -> dict[str, Any]:
    return {
        "label": w.label,
        "start": jsonable(w.start),
        "end": jsonable(w.end),
        "covered": w.covered,
        "figures": {name: _figure(getattr(w, name)) for name in _FIGURES},
        "drawdown": {
            "peak_date": jsonable(w.peak_date),
            "trough_date": jsonable(w.trough_date),
            "recovery_date": jsonable(w.recovery_date),
            "max_days_under_water": w.max_days_under_water,
        },
        "relative": {name: _figure(getattr(w.relative, name)) for name in _RELATIVE},
    }


def _figure(f: RiskFigure) -> dict[str, Any]:
    # Only what Pedro needs to describe the figure: empty flags and absent reasons are left out.
    figure: dict[str, Any] = {"value": f.value, "n_obs": f.n_obs}
    if f.flags:
        figure["flags"] = list(f.flags)
    if f.reason is not None:
        figure["reason"] = f.reason
    if f.standard_error is not None:
        figure["standard_error"] = f.standard_error
    return figure
