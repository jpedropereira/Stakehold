"""`get_holdings`: what the user owns. Preloaded by the runner every turn, never offered to the
model (docs/tools-and-loop.md, "Holdings are preloaded, not chosen")."""

from datetime import date
from decimal import Decimal
from typing import Any

from agent.clients.portfolio import Holding, PortfolioClient, PortfolioError
from agent.tools.base import ToolContext, ToolKind, ToolResult
from agent.tools.shaping import UNITS, failure, fit, jsonable, percent
from pydantic import BaseModel, ConfigDict

MAX_HOLDINGS = 50

# Typed by the user; the rest are app-validated tickers and numbers.
UNTRUSTED_PATHS = ("holdings[].account_label", "holdings[].accounts[].account_label")


class HoldingsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GetHoldings:
    name = "get_holdings"
    description = (
        "The user's current holdings across every account: each ticker's quantity, market "
        "value, cost basis and returns, how it splits across accounts, and the portfolio's "
        "totals. Ordered by market value, largest first. A null market value means the holding "
        "isn't priced yet; a null native_currency means its accounts hold it in different "
        "currencies. `price_date` is the totals' date unless a holding gives its own, which is "
        "null when the holding isn't priced. "
        "`account_label` names the account when a holding is in one; `accounts` shows the split "
        "when it's in several."
    )
    kind = ToolKind.READ
    input_model = HoldingsArgs

    def __init__(self, client: PortfolioClient) -> None:
        self._client = client

    async def run(self, ctx: ToolContext, args: BaseModel) -> ToolResult:
        try:
            holdings = await self._client.get_holdings(ctx.token)
        except PortfolioError as error:
            return failure(error)

        ordered = sorted(holdings.holdings, key=_by_market_value)
        shown = ordered[:MAX_HOLDINGS]
        totals = holdings.totals
        as_of = None if totals is None else totals.price_date

        def build(n: int) -> dict[str, Any]:
            return {
                "holdings": [_holding(h, as_of) for h in shown[:n]],
                "count": len(ordered),
                "omitted": len(ordered) - n,
                "totals": (
                    None
                    if totals is None
                    else {
                        k: percent(v) if k in _PERCENT else jsonable(v)
                        for k, v in totals.model_dump().items()
                    }
                ),
                "units": UNITS,
            }

        content, truncated = fit(build, len(shown), tool=self.name, untrusted_paths=UNTRUSTED_PATHS)
        return ToolResult(
            content=content,
            data=holdings.model_dump(mode="json"),
            untrusted_paths=UNTRUSTED_PATHS,
            truncated=truncated,
        )


# The totals' fields portfolio sends as fractions, given in percent (shaping.UNITS).
_PERCENT = frozenset({"total_return_pct"})


def _by_market_value(holding: Holding) -> tuple[bool, Decimal, str]:
    # Unpriced holdings last, by ticker; priced ones largest first.
    value = holding.market_value_eur
    return (value is None, -(value or Decimal(0)), holding.canonical_ticker)


def _holding(h: Holding, as_of: date | None) -> dict[str, Any]:
    """Compact, so 50 holdings fit the cap: fields another one already implies are left out.

    - `priced` and `mixed_currency`: a null market value says unpriced, a null `native_currency`
      says mixed.
    - `price_date`: given only when it isn't the totals' date, so as null on an unpriced holding.
    - `unrealized_return_pct`: the total return's pct and the EUR figures cover it.
    - One account: its label on the holding. Several: how the holding splits across them.
    """
    holding: dict[str, Any] = {
        "ticker": h.canonical_ticker,
        "quantity": jsonable(h.quantity),
        "native_currency": h.native_currency,
        "market_value_eur": jsonable(h.market_value_eur),
        "cost_basis_eur": jsonable(h.cost_basis_eur),
        "unrealized_return_eur": jsonable(h.unrealized_return_eur),
        "dividends_received_eur": jsonable(h.dividends_received_eur),
        "total_return_eur": jsonable(h.total_return_eur),
        "total_return_pct": percent(h.total_return_pct),
    }
    if h.price_date != as_of:
        holding["price_date"] = jsonable(h.price_date)
    if len(h.accounts) == 1:
        holding["account_label"] = h.accounts[0].account_label
    else:
        holding["accounts"] = [
            {
                "account_label": a.account_label,
                "quantity": jsonable(a.quantity),
                "market_value_eur": jsonable(a.market_value_eur),
            }
            for a in h.accounts
        ]
    return holding
