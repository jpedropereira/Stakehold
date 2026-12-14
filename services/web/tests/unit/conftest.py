import pytest
from portfolio.holdings.mix import build_holdings_mix
from web.portfolio_client.base import DefaultMix


@pytest.fixture
def holdings_mix_from():
    """Let page fakes serve a portfolio mix from their existing holdings scenarios."""

    def make_mix(holdings):
        mix = build_holdings_mix(holdings)
        return DefaultMix(
            assets=tuple((a.ticker, a.weight) for a in mix.assets),
            market_values={a.ticker: a.market_value_eur for a in mix.assets},
            unpriced=tuple(e.ticker for e in mix.excluded if e.reason == "unpriced"),
            unweighted=tuple(e.ticker for e in mix.excluded if e.reason == "non_positive_weight"),
            dropped=tuple(e.ticker for e in mix.excluded if e.reason == "over_cap"),
        )

    return make_mix
