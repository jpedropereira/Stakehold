"""The `PortfolioClient` port: the reads Pedro's tools make, and the shapes they come back in.

- **No method takes a user.** Identity is the delegated token, passed per call from the turn's
  `ToolContext`; `portfolio` takes `user_id` from its `sub`. There is no argument a tool, or a
  model, could set to another user's id (.claude/rules/tools.md).
- **No method writes.** `agent` has no write scope, and the port has no write method to call.
- **The models mirror only the fields the tools use**, from `portfolio`'s response models
  (services/portfolio/src/portfolio/api/models.py). Extra fields are ignored, so `portfolio` can
  add one without breaking `agent`; a missing or mistyped one fails as `PortfolioBadResponse`.
  Money and returns stay `Decimal`, so a tool shows them with the precision `portfolio` sent.
- `excluded[].reason` is deliberately not read: it's `portfolio`'s wording of `status`, and tools
  send the status as a closed code instead (docs/tools-and-loop.md, "Untrusted fields").
"""

from datetime import date
from decimal import Decimal
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError

# --- errors ---


class PortfolioError(Exception):
    """A read from `portfolio` failed. Messages name the route and the kind of failure only:
    never the token, never the response body."""


class PortfolioUnavailable(PortfolioError):
    """`portfolio` couldn't be reached, timed out or answered 5xx."""


class PortfolioRejected(PortfolioError):
    """`portfolio` refused the delegated token (401) or the user (403)."""


class PortfolioBadResponse(PortfolioError):
    """`portfolio` answered, but not with what the route promises."""


# --- response shapes ---


class _Shape(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class HoldingAccount(_Shape):
    account_label: str
    quantity: Decimal
    market_value_eur: Decimal | None


class Holding(_Shape):
    canonical_ticker: str
    quantity: Decimal
    priced: bool
    price_date: date | None
    native_currency: str | None
    mixed_currency: bool
    cost_basis_eur: Decimal
    market_value_eur: Decimal | None
    unrealized_return_eur: Decimal | None
    unrealized_return_pct: Decimal | None
    dividends_received_eur: Decimal | None
    total_return_eur: Decimal | None
    total_return_pct: Decimal | None
    accounts: tuple[HoldingAccount, ...]


class HoldingsTotals(_Shape):
    price_date: date
    market_value_eur: Decimal
    cost_basis_eur: Decimal
    dividends_received_eur: Decimal
    total_return_eur: Decimal
    total_return_pct: Decimal | None


class Holdings(_Shape):
    holdings: tuple[Holding, ...]
    totals: HoldingsTotals | None


class ValuePoint(_Shape):
    price_date: date
    market_value_eur: Decimal
    cost_basis_eur: Decimal
    dividends_received_eur: Decimal
    total_return_eur: Decimal
    total_return_pct: Decimal | None


class PortfolioReturns(_Shape):
    series: tuple[ValuePoint, ...]


class TwrPoint(_Shape):
    price_date: date
    twr_return: Decimal | None
    twr_growth: Decimal


class ExcludedHolding(_Shape):
    ticker: str
    # not_tracked, no_history, no_fx_rate or failed, as portfolio writes it.
    status: str


class PortfolioTwr(_Shape):
    base_date: date | None
    points: tuple[TwrPoint, ...]
    n_gaps: int
    n_excluded: int
    excluded: tuple[ExcludedHolding, ...]


class RiskFigure(_Shape):
    value: float | None
    n_obs: int
    flags: tuple[str, ...]
    reason: str | None
    standard_error: float | None = None


class RelativeRisk(_Shape):
    beta: RiskFigure
    correlation: RiskFigure
    tracking_error: RiskFigure
    information_ratio: RiskFigure


class ExPostWindow(_Shape):
    label: str
    start: date
    end: date
    covered: bool
    cumulative_return: RiskFigure
    cagr: RiskFigure
    volatility: RiskFigure
    downside_deviation: RiskFigure
    sharpe: RiskFigure
    sortino: RiskFigure
    max_drawdown: RiskFigure
    calmar: RiskFigure
    var_95: RiskFigure
    cvar_95: RiskFigure
    var_99: RiskFigure
    cvar_99: RiskFigure
    peak_date: date | None
    trough_date: date | None
    recovery_date: date | None
    max_days_under_water: int | None
    relative: RelativeRisk


class BenchmarkStatus(_Shape):
    ticker: str
    available: bool
    reason: str | None
    first_date: date | None


class ExPostRisk(_Shape):
    base_date: date | None
    end_date: date | None
    rf_available: bool
    benchmark: BenchmarkStatus
    windows: tuple[ExPostWindow, ...]
    n_excluded: int
    excluded: tuple[ExcludedHolding, ...]


def parse[T: BaseModel](model: type[T], path: str, body: Any) -> T:
    """Validate a response body. Shared by the HTTP client and the fake, so a fixture of the
    wrong shape fails in an eval the way a real response would in production."""
    try:
        return model.model_validate(body)
    except ValidationError:
        # The validation error quotes the body's values; the message names the route only.
        raise PortfolioBadResponse(f"{path}: response didn't match the expected shape") from None


# --- the port ---


class PortfolioClient(Protocol):
    async def get_holdings(self, token: SecretStr) -> Holdings: ...

    async def get_portfolio_returns(
        self, token: SecretStr, *, start: date | None, end: date | None
    ) -> PortfolioReturns: ...

    async def get_portfolio_twr(self, token: SecretStr) -> PortfolioTwr: ...

    async def get_ex_post_risk(self, token: SecretStr) -> ExPostRisk: ...
