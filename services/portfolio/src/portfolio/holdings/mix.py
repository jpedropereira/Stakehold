"""The default mix for simulations that start from a user's current holdings."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from portfolio.holdings.aggregator import Holding

# Bound simulation fan-out and the size of long-history responses.
MAX_BACKTEST_ASSETS = 50
MixExclusionReason = Literal["unpriced", "non_positive_weight", "over_cap"]


@dataclass(frozen=True)
class MixAsset:
    ticker: str
    weight: Decimal
    market_value_eur: Decimal


@dataclass(frozen=True)
class MixExclusion:
    ticker: str
    reason: MixExclusionReason


@dataclass(frozen=True)
class HoldingsMix:
    assets: tuple[MixAsset, ...]
    excluded: tuple[MixExclusion, ...]


def build_holdings_mix(holdings: Sequence[Holding]) -> HoldingsMix:
    """Use the priced rows' own total, which excludes closed positions.

    Keep shares of that original total after exclusions so downstream simulations can
    normalize over the subset they actually measure.
    """
    total = sum(
        (h.market_value_eur for h in holdings if h.priced and h.market_value_eur is not None),
        Decimal(0),
    )
    assets: list[MixAsset] = []
    unpriced: list[MixExclusion] = []
    unweighted: list[MixExclusion] = []
    for holding in holdings:
        ticker = holding.canonical_ticker
        value = holding.market_value_eur
        if not holding.priced:
            unpriced.append(MixExclusion(ticker, "unpriced"))
            continue
        weight = value / total if value is not None and total else Decimal(0)
        if value is None or weight <= 0:
            unweighted.append(MixExclusion(ticker, "non_positive_weight"))
        else:
            assets.append(MixAsset(ticker, weight, value))

    assets.sort(key=lambda asset: (-asset.weight, asset.ticker))
    over_cap = [MixExclusion(asset.ticker, "over_cap") for asset in assets[MAX_BACKTEST_ASSETS:]]
    return HoldingsMix(tuple(assets[:MAX_BACKTEST_ASSETS]), (*unpriced, *unweighted, *over_cap))
