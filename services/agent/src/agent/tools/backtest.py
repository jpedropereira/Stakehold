"""`get_backtest`: how a mix would have done. The mix on the user's Labs page when there is one,
otherwise the current holdings mix (docs/tools-and-loop.md, "Where a mix comes from")."""

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from agent.clients.portfolio import (
    BACKTEST_PERIODS,
    Backtest,
    HoldingsMix,
    Mix,
    PortfolioClient,
    PortfolioError,
    Rebalance,
)
from agent.tools.base import ToolContext, ToolKind, ToolResult
from agent.tools.shaping import (
    ASSET_STATUS_DOC,
    MIX_EXCLUSION_DOC,
    NOT_MEASURED_DOC,
    NOTHING_MEASURABLE,
    UNITS,
    failure,
    fit,
    jsonable,
    left_out_of_mix,
    no_priced_holdings,
    not_included,
    percent,
)
from pydantic import BaseModel, ConfigDict

LABS_ROUTE = "/labs"
# Labs shows no backtest for its edited mix: every row cleared, or an edit with errors and no
# earlier mix to show instead. Not the holdings, which Labs shows only on its default view.
EMPTY_PAGE_MIX = "empty_page_mix"
_COLUMNS = ("ticker", "weight", *BACKTEST_PERIODS)


class BacktestArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GetBacktest:
    name = "get_backtest"
    description = (
        "How a mix would have done, held over each period ending on `end_date` (1M, 3M, 6M, 1Y, "
        "2Y, 5Y, Max). The mix is the one on the user's Labs page when they're on it with a mix "
        "(`mix_source` page, with the page's rebalancing), otherwise the current holdings, each "
        "priced holding weighted by its market value (`mix_source` holdings, not rebalanced). "
        "`returns` has one row for the mix (ticker null) and one per asset, with its normalised "
        "weight and its return over each period; null means it doesn't cover the period. "
        "`periods` gives each period's dates, the assets that don't cover it (`not_covered`), "
        "those the mix left out for it and re-weighted the rest (`mix_left_out`), and assets "
        f"measured from another start (`asset_starts`). {ASSET_STATUS_DOC} {MIX_EXCLUSION_DOC} "
        f"{NOT_MEASURED_DOC} Code empty_page_mix: the Labs page has no mix to backtest (the "
        "user cleared it, or their edit has errors and there's no earlier mix), so it shows no "
        "backtest either."
    )
    kind = ToolKind.READ
    input_model = BacktestArgs

    def __init__(self, client: PortfolioClient) -> None:
        self._client = client

    async def run(self, ctx: ToolContext, args: BaseModel) -> ToolResult:
        page_mix, rebalance = _from_page(ctx.page_context)
        holdings_mix: HoldingsMix | None = None
        if page_mix == ():
            content = {
                "measured": False,
                "code": EMPTY_PAGE_MIX,
                "mix_source": "page",
                "rebalance": rebalance.value,
            }
            return _result(content, None, None)
        try:
            if page_mix is not None:
                mix, source = page_mix, "page"
            else:
                holdings_mix = await self._client.get_holdings_mix(ctx.token)
                if not holdings_mix.assets:
                    return _result(no_priced_holdings(holdings_mix), holdings_mix, None)
                mix, source = holdings_mix.mix(), "holdings"
            backtest = await self._client.get_backtest(ctx.token, mix=mix, rebalance=rebalance)
        except PortfolioError as error:
            return failure(error)

        stated: dict[str, Any] = {"mix_source": source, "rebalance": rebalance.value}
        if holdings_mix is not None:
            stated["left_out_of_mix"] = left_out_of_mix(holdings_mix)
        if backtest.mix is None:
            content = {
                "measured": False,
                "code": NOTHING_MEASURABLE,
                **stated,
                "not_included": not_included(backtest.statuses),
            }
            return _result(content, holdings_mix, backtest)

        mix_row = _row(None, backtest.mix.weight, backtest.mix.periods)
        asset_rows = [_row(a.ticker, a.weight, a.periods) for a in backtest.assets]
        periods = _periods(backtest)

        def build(n: int) -> dict[str, Any]:
            return {
                "measured": True,
                **stated,
                "end_date": jsonable(backtest.end_date),
                "returns": {
                    "columns": list(_COLUMNS),
                    # The mix row always stays; asset rows past the cap go from the end.
                    "rows": [mix_row, *asset_rows[:n]],
                    "omitted": len(asset_rows) - min(n, len(asset_rows)),
                },
                "periods": periods,
                "not_included": not_included(backtest.statuses),
                "units": UNITS,
            }

        content, truncated = fit(build, len(asset_rows), tool=self.name, untrusted_paths=())
        return _result(content, holdings_mix, backtest, truncated)


def _from_page(page: Mapping[str, Any] | None) -> tuple[Mix | None, Rebalance]:
    """The mix and rebalancing Labs backtests, when the user is on it. The mix is None on its
    default view (the holdings, which the tool reads itself) and empty when Labs shows no
    backtest. The rebalancing applies to either mix, as on the page. Page context is
    schema-validated by the API (tickers in the app's pattern, finite positive weights, at most
    50), and a tampered mix only changes a calculation over market data."""
    if not page or page.get("route") != LABS_ROUTE:
        return None, Rebalance.NONE
    params = page.get("params") or {}
    try:
        rebalance = Rebalance(params.get("rebalance", Rebalance.NONE))
    except ValueError:
        rebalance = Rebalance.NONE
    page_mix = page.get("mix")
    if page_mix is None:
        return None, rebalance
    return tuple((ticker, Decimal(str(weight))) for ticker, weight in page_mix.items()), rebalance


def _row(ticker: str | None, weight: Decimal, periods: Mapping[str, Any]) -> list[Any]:
    return [
        ticker,
        percent(weight),
        *(percent(periods[p].return_pct) if p in periods else None for p in BACKTEST_PERIODS),
    ]


def _periods(backtest: Backtest) -> dict[str, dict[str, Any]]:
    assert backtest.mix is not None
    periods: dict[str, dict[str, Any]] = {}
    for p in BACKTEST_PERIODS:
        own = backtest.mix.periods.get(p)
        if own is None:
            continue
        period: dict[str, Any] = {"start": jsonable(own.start), "end": jsonable(own.end)}
        uncovered = [
            a.ticker for a in backtest.assets if p in a.periods and not a.periods[p].covered
        ]
        if uncovered:
            period["not_covered"] = uncovered
        if own.left_out:
            period["mix_left_out"] = list(own.left_out)
        starts = {
            a.ticker: jsonable(a.periods[p].start)
            for a in backtest.assets
            if p in a.periods and a.periods[p].covered and a.periods[p].start != own.start
        }
        if starts:
            period["asset_starts"] = starts
        periods[p] = period
    return periods


def _result(
    content: dict[str, Any],
    holdings_mix: HoldingsMix | None,
    backtest: Backtest | None,
    truncated: bool = False,
) -> ToolResult:
    return ToolResult(
        content=content,
        data={
            "holdings_mix": None if holdings_mix is None else holdings_mix.model_dump(mode="json"),
            "backtest": None if backtest is None else backtest.model_dump(mode="json"),
        },
        truncated=truncated,
    )
