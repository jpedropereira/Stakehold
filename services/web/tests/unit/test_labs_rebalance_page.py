"""LF-2: /labs's rebalancing switch. Buy and hold, monthly, quarterly or yearly, held in the
query string as `?rebalance=` beside the period, the risk window and the benchmark, and sent to
portfolio's backtest. A choice changes the table, the chart and the risk section together, so
each option is a plain link that reloads the page at the returns.

Its own minimal fakes, copied from test_labs_page.py: only the calls this page makes.
"""

import html as html_lib
import logging
import re
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from web import settings as settings_module
from web.api.app import create_app
from web.api.deps import get_auth_client, get_portfolio_client
from web.auth_client.base import AuthResult, AuthUser
from web.auth_client.errors import SessionInvalid
from web.portfolio_client.base import (
    BACKTEST_PERIODS,
    BACKTEST_REBALANCES,
    Backtest,
    BacktestAssetStatus,
    BacktestGrowth,
    BacktestPeriodReturn,
    BacktestRow,
    Holding,
    Holdings,
)
from web.settings import Settings

SESSION_COOKIE = "stakehold_session=tok; Path=/; HttpOnly; SameSite=lax"
END = date(2026, 10, 9)


class FakeAuthClient:
    def __init__(self):
        self.validate_result: AuthResult | None = None

    async def validate_session(self, *, cookie_header):
        if self.validate_result is None:
            raise SessionInvalid("no session")
        return self.validate_result


class FakePortfolioClient:
    def __init__(self, holdings_mix_from):
        self.holdings_mix_from = holdings_mix_from
        self.holdings = Holdings(holdings=(), totals=None)
        self.backtest_result: Backtest | None = None
        self.rebalances: list[str] = []
        self.periods: list[str] = []

    async def list_tickers(self):
        return ["IWDA.AS", "AAPL"]

    async def list_tracked_tickers(self, *, requested_by=None, statuses=None, tickers=None):
        return [SimpleNamespace(ticker="IWDA.AS", display_name=None, status="ready")]

    async def get_holdings_mix(self, *, user_id):
        return self.holdings_mix_from(self.holdings.holdings)

    async def list_saved_labs(self, *, user_id):
        return []

    async def backtest(self, *, assets, period, benchmark, rebalance):
        self.periods.append(period)
        self.rebalances.append(rebalance)
        return self.backtest_result


def _settings() -> Settings:
    return Settings(
        auth_api_url="http://auth.internal",
        internal_secret="test-secret",  # pragma: allowlist secret
        portfolio_api_url="http://portfolio.internal",
        portfolio_internal_secret="test-portfolio-secret",  # pragma: allowlist secret
        brand_dir=settings_module._DEFAULT_BRAND_DIR,
        cookie_secure=False,
        api_host="127.0.0.1",
        api_port=8000,
        http_timeout_seconds=5.0,
    )


@pytest.fixture
def client(holdings_mix_from):
    fake_auth, fake_portfolio = FakeAuthClient(), FakePortfolioClient(holdings_mix_from)
    app = create_app(_settings())
    app.dependency_overrides[get_auth_client] = lambda: fake_auth
    app.dependency_overrides[get_portfolio_client] = lambda: fake_portfolio
    with TestClient(app) as test_client:
        user = AuthUser(user_id="u1", email="ann@example.com", display_name="Ann")
        fake_auth.validate_result = AuthResult(user=user, set_cookie=SESSION_COOKIE)
        test_client.cookies.set("stakehold_session", "tok")
        _with_a_backtest(fake_portfolio)
        yield test_client, fake_portfolio


def _holding(ticker, value):
    return Holding(
        canonical_ticker=ticker,
        quantity=Decimal("1"),
        average_cost_eur=Decimal("1"),
        cost_basis_eur=Decimal("1"),
        native_currency="EUR",
        mixed_currency=False,
        average_cost_native=Decimal("1"),
        market_value_native=Decimal(value),
        priced=True,
        price_date=END,
        market_value_eur=Decimal(value),
        unrealized_return_eur=None,
        unrealized_return_pct=None,
        dividends_received_eur=None,
        total_return_eur=None,
        total_return_pct=None,
        accounts=(),
    )


def _row(ticker, weight):
    period = BacktestPeriodReturn(
        start=date(2025, 10, 9), end=END, covered=True, return_pct=Decimal("0.01"), gaps=0
    )
    return BacktestRow(
        ticker=ticker, weight=Decimal(weight), periods={p: period for p in BACKTEST_PERIODS}
    )


def _with_a_backtest(fake_portfolio):
    fake_portfolio.holdings = Holdings(holdings=(_holding("IWDA.AS", "100"),), totals=None)
    fake_portfolio.backtest_result = Backtest(
        end_date=END,
        mix=_row(None, "1"),
        assets=(_row("IWDA.AS", "1"),),
        growth=BacktestGrowth(
            period="1Y",
            dates=(date(2025, 10, 9), END),
            mix=(Decimal("0"), Decimal("0.01")),
            assets={"IWDA.AS": (Decimal("0"), Decimal("0.01"))},
            left_out=(),
        ),
        statuses=(BacktestAssetStatus(ticker="IWDA.AS", status="included", reason=None),),
    )


def _page(test_client, query=""):
    response = test_client.get("/labs" + query)
    assert response.status_code == 200
    return response.text


def _text(html):
    return " ".join(html_lib.unescape(re.sub(r"<[^>]+>", "", html)).split())


def _switch(html):
    """(label, href, current) for each rebalancing option, in order."""
    group = re.search(r'<div class="segmented labs-rebalance".*?</div>', html, re.S)
    assert group, "no rebalancing switch"
    return [
        (label, html_lib.unescape(href), bool(current))
        for href, current, label in re.findall(
            r'<a [^>]*href="([^"]*)"( aria-current="true")?[^>]*>([^<]+)<', group.group(0)
        )
    ]


def _kept(html, wrapper_id):
    match = re.search(rf'<div id="{wrapper_id}"[^>]*>(.*?)</div>', html, re.S)
    assert match, f"no #{wrapper_id}"
    return dict(re.findall(r'name="([^"]+)" value="([^"]*)"', match.group(1)))


def test_the_backtest_is_buy_and_hold_by_default(client):
    test_client, fake = client

    html = _page(test_client)

    assert fake.rebalances == ["none"]
    assert [label for label, _, current in _switch(html) if current] == ["Buy and hold"]
    assert "bought on its first day and held" in _text(html)


@pytest.mark.parametrize("rebalance", BACKTEST_REBALANCES)
def test_the_backtest_asks_for_the_rebalancing_in_the_query_string(client, rebalance):
    test_client, fake = client

    _page(test_client, f"?rebalance={rebalance}")

    assert fake.rebalances == [rebalance]


@pytest.mark.parametrize("rebalance", ["bogus", "Monthly", "weekly", ""])
def test_an_unknown_rebalancing_falls_back_to_buy_and_hold(client, rebalance, caplog):
    test_client, fake = client

    with caplog.at_level(logging.INFO, logger="web.api.labs"):
        html = _page(test_client, f"?rebalance={rebalance}")

    assert fake.rebalances == ["none"]
    assert [label for label, _, current in _switch(html) if current] == ["Buy and hold"]
    if rebalance:
        assert f"labs: unknown rebalancing {rebalance!r}, showing none." in caplog.messages


def test_the_switch_offers_each_option_and_marks_the_current_one(client):
    test_client, _ = client

    links = _switch(_page(test_client, "?rebalance=quarterly"))

    assert [label for label, _, _ in links] == ["Buy and hold", "Monthly", "Quarterly", "Yearly"]
    # Back at the returns table, for the reload a choice always is.
    assert [href for _, href, _ in links] == [
        f"/labs?rebalance={r}#labs-returns-title" for r in BACKTEST_REBALANCES
    ]
    assert [label for label, _, current in links if current] == ["Quarterly"]


def test_the_switch_keeps_the_rest_of_the_query_string(client):
    test_client, _ = client

    links = _switch(_page(test_client, "?ticker=IWDA.AS&weight=100&period=5Y&rebalance=monthly"))

    assert links[3][1] == "/labs?ticker=IWDA.AS&weight=100&period=5Y&rebalance=yearly" + (
        "#labs-returns-title"
    )


def test_the_period_links_and_the_mix_form_keep_the_rebalancing(client):
    test_client, _ = client

    html = _page(test_client, "?rebalance=monthly&period=5Y")

    periods = re.search(r'<div class="segmented labs-periods".*?</div>', html, re.S).group(0)
    hrefs = re.findall(r'href="([^"]*)"', periods)
    assert hrefs and all("rebalance=monthly" in html_lib.unescape(h) for h in hrefs)
    assert _kept(html, "labs-form-kept")["rebalance"] == "monthly"


def test_a_save_carries_the_rebalancing_back_to_the_page(client):
    test_client, _ = client

    html = _page(test_client, "?ticker=IWDA.AS&weight=100&rebalance=yearly")

    save = re.search(r'<form method="post" action="/labs/saved".*?</form>', html, re.S).group(0)
    assert '<input type="hidden" name="rebalance" value="yearly">' in save


def test_removing_a_row_keeps_the_rebalancing(client):
    test_client, _ = client

    response = test_client.get(
        "/labs?ticker=IWDA.AS&weight=50&ticker=AAPL&weight=50&remove=1&rebalance=monthly",
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "rebalance=monthly" in response.headers["location"]


@pytest.mark.parametrize(
    "rebalance, phrase",
    [
        ("monthly", "and rebalanced to those weights at the end of each month"),
        ("quarterly", "and rebalanced to those weights at the end of each quarter"),
        ("yearly", "and rebalanced to those weights at the end of each year"),
    ],
)
@pytest.mark.parametrize("mix", ["", "&ticker=IWDA.AS&weight=100"])
def test_the_subtitle_says_how_the_mix_was_held(client, rebalance, phrase, mix):
    # Both subtitles, the holdings' and an edited mix's, name the weights it goes back to.
    test_client, _ = client

    text = _text(_page(test_client, f"?rebalance={rebalance}{mix}"))

    assert phrase in text
    assert "bought on its first day and held" not in text


def test_the_glossary_explains_rebalancing(client):
    test_client, _ = client

    html = test_client.get("/glossary").text

    assert '<dt id="rebalancing">Rebalancing</dt>' in html
    assert 'href="/glossary#rebalancing"' in _page(test_client, "?rebalance=monthly")
