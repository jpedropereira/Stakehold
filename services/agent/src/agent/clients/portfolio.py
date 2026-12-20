"""The `PortfolioClient` port: the reads Pedro's tools make, and the shapes they come back in.

- **No method takes a user.** Identity is the delegated token, passed per call from the turn's
  `ToolContext`; `portfolio` takes `user_id` from its `sub`. There is no argument a tool, or a
  model, could set to another user's id (.claude/rules/tools.md).
- **No method writes.** `agent` has no write scope, and the port has no write method to call.
- **The models mirror only the fields the tools use**, from `portfolio`'s response models
  (services/portfolio/src/portfolio/api/models.py). Extra fields are ignored, so `portfolio` can
  add one without breaking `agent`; a missing or mistyped one fails as `PortfolioBadResponse`.
  Money and returns stay `Decimal`, so a tool shows them with the precision `portfolio` sent.
- `excluded[].reason` and `statuses[].reason` are deliberately not read: they're `portfolio`'s
  wording of `status`, and tools send the status as a closed code instead
  (docs/tools-and-loop.md, "Untrusted fields").
- **A mix never comes from a model.** The mix-based routes take one from the caller: the tools
  pass `portfolio`'s own holdings mix (`get_holdings_mix`) or the page's schema-validated Labs
  mix (docs/tools-and-loop.md, "Where a mix comes from").
"""

from datetime import date
from decimal import Decimal
from enum import StrEnum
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


class SeriesRisk(_Shape):
    """One series' figures over one window: an ex-post window's, or ex-ante's constant-weight
    mix's."""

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


class ExPostWindow(SeriesRisk):
    label: str
    start: date
    end: date
    covered: bool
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


# --- slice 2 (PD-31): the holdings mix and the routes that take a mix ---


class StandardWindow(StrEnum):
    """`portfolio`'s standard risk windows (services/portfolio/src/portfolio/risk/windows.py)."""

    Y1 = "1Y"
    Y3 = "3Y"
    Y5 = "5Y"
    Y10 = "10Y"
    MAX = "Max"


class Rebalance(StrEnum):
    """How a backtest rebalances the mix (portfolio's `labs/calculator.py`)."""

    NONE = "none"
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    YEARLY = "yearly"


# portfolio's backtest periods, shortest first: each row's return table has every one.
BACKTEST_PERIODS = ("1M", "3M", "6M", "1Y", "2Y", "5Y", "Max")

# Ticker to weight, in the order sent. Weights are any positive numbers: portfolio normalises
# them over the assets it can measure.
Mix = tuple[tuple[str, Decimal], ...]


class MixAsset(_Shape):
    ticker: str
    weight: Decimal


class MixExclusion(_Shape):
    ticker: str
    # unpriced, non_positive_weight or over_cap, as portfolio writes it.
    reason: str


class HoldingsMix(_Shape):
    assets: tuple[MixAsset, ...]
    excluded: tuple[MixExclusion, ...]

    def mix(self) -> Mix:
        return tuple((a.ticker, a.weight) for a in self.assets)


class AssetStatus(_Shape):
    ticker: str
    # included, excluded (ex-ante), not_tracked, no_history, no_fx_rate or failed.
    status: str


class ExAnteWindow(_Shape):
    label: str
    requested_start: date
    start: date | None
    end: date
    limited_by: tuple[str, ...]


class ExAnteHolding(_Shape):
    ticker: str
    weight: float
    volatility: float | None
    mcr: float | None
    cr: float | None
    pcr: float | None
    corr_with_portfolio: float | None


class ExAnteRisk(_Shape):
    rf_available: bool
    window: ExAnteWindow | None
    statuses: tuple[AssetStatus, ...]
    sigma_p: RiskFigure | None
    diversification_ratio: RiskFigure | None
    effective_n: float | None
    holdings: tuple[ExAnteHolding, ...] | None
    constant_weight: SeriesRisk | None


class LookThroughAsset(_Shape):
    ticker: str
    status: str  # included, not_tracked or failed
    kind: str | None  # look_through, direct, commodity or unmapped
    weight: Decimal | None
    matched_in: str | None
    note: str | None  # one of portfolio's fixed notes (look_through/flows.py)


class LookThroughSnapshot(_Shape):
    # `fund_key` isn't read: it names a config entry, which Pedro has no use for.
    ticker: str
    as_of_date: date


class LookThroughBucket(_Shape):
    label: str
    weight: Decimal
    kind: str  # known, unknown, unmapped or other


class LookThroughConcentration(_Shape):
    top_shares: dict[int, Decimal]
    known_share: Decimal
    herfindahl: Decimal | None
    effective_n: Decimal | None
    reason: str | None


class LookThroughDimension(_Shape):
    label: str
    buckets: tuple[LookThroughBucket, ...]  # heaviest first
    concentration: LookThroughConcentration


class LookThroughName(_Shape):
    issuer: str
    location: str | None
    weight: Decimal
    sources: tuple[str, ...]


class LookThroughNames(_Shape):
    top: tuple[LookThroughName, ...]  # the heaviest, at most 25
    n_names: int
    concentration: LookThroughConcentration


class LookThroughExposures(_Shape):
    snapshots: tuple[LookThroughSnapshot, ...]
    coverage: dict[str, Decimal]
    dimensions: dict[str, LookThroughDimension]
    names: LookThroughNames


class LookThrough(_Shape):
    assets: tuple[LookThroughAsset, ...]
    exposures: LookThroughExposures | None


class PeriodReturn(_Shape):
    start: date
    end: date
    covered: bool
    return_pct: Decimal | None
    gaps: int
    left_out: tuple[str, ...] = ()


class BacktestRow(_Shape):
    ticker: str | None  # None for the mix
    weight: Decimal
    periods: dict[str, PeriodReturn]


class Backtest(_Shape):
    end_date: date | None
    mix: BacktestRow | None
    assets: tuple[BacktestRow, ...]
    statuses: tuple[AssetStatus, ...]
    rebalance: Rebalance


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

    async def get_holdings_mix(self, token: SecretStr) -> HoldingsMix: ...

    async def get_ex_ante_risk(
        self, token: SecretStr, *, mix: Mix, window: StandardWindow
    ) -> ExAnteRisk: ...

    async def get_look_through(self, token: SecretStr, *, mix: Mix) -> LookThrough: ...

    async def get_backtest(
        self, token: SecretStr, *, mix: Mix, rebalance: Rebalance
    ) -> Backtest: ...


def mix_body(mix: Mix) -> list[dict[str, str]]:
    """A mix as the mix-based routes take it. Shared by the HTTP client and the fake, so the fake
    records what would be sent."""
    return [{"ticker": ticker, "weight": format(weight, "f")} for ticker, weight in mix]


# Every period comes back in a backtest's return table whatever `period` asks; it only sizes the
# growth series, which no tool reads. So the shortest is asked for.
BACKTEST_GROWTH_PERIOD = "1M"


def ex_ante_body(mix: Mix, window: StandardWindow) -> dict[str, Any]:
    # portfolio's default benchmark, as for ex-post (docs/tools-and-loop.md, "Arguments").
    return {"assets": mix_body(mix), "window": window.value}


def look_through_body(mix: Mix) -> dict[str, Any]:
    return {"assets": mix_body(mix)}


def backtest_body(mix: Mix, rebalance: Rebalance) -> dict[str, Any]:
    return {
        "assets": mix_body(mix),
        "period": BACKTEST_GROWTH_PERIOD,
        "rebalance": rebalance.value,
    }
