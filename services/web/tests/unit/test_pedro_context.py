"""The page context sent with each message to Pedro (chat-ui.md, "Page context"; PD-25).

It says where the user is, from an allow-list per route, and nothing else: no figures, and no
parameter off the list. agent validates it again (PageContext, extra="forbid"), so anything here
that agent would refuse would cost the user their message.
"""

import re

import pytest
from web.pedro_context import page_context

_PARAM_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_TICKER = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,14}$")


@pytest.mark.parametrize("page", ["/", "/accounts", "/glossary", "/tickers", "/risk/concentration"])
def test_a_page_without_parameters_sends_its_route(page):
    assert page_context(page) == {"route": page}


def test_parameters_off_the_list_are_dropped():
    assert page_context("/glossary?q=secret&utm_source=x") == {"route": "/glossary"}


def test_the_fragment_is_ignored():
    assert page_context("/glossary#total-return") == {"route": "/glossary"}


def test_portfolio_sends_its_account_filter():
    assert page_context("/portfolio?account=main") == {"route": "/portfolio", "account": "main"}
    assert page_context("/portfolio") == {"route": "/portfolio"}


def test_account_holdings_sends_the_account():
    assert page_context("/accounts/holdings?account=Joint%20ISA") == {
        "route": "/accounts/holdings",
        "account": "Joint ISA",
    }


def test_transactions_sends_the_account_and_its_filters():
    assert page_context(
        "/transactions?account=main&from=2026-01-01&type=buy&ticker=AAPL&page=3"
    ) == {
        "route": "/transactions",
        "account": "main",
        "params": {"from": "2026-01-01", "type": "buy", "ticker": "AAPL"},
    }


def test_risk_pages_send_their_view():
    assert page_context("/risk?benchmark=IWDA.AS") == {
        "route": "/risk",
        "params": {"benchmark": "IWDA.AS"},
    }
    assert page_context("/risk/ex-ante?ex_ante_window=1Y&exclude=AAPL&exclude=MSFT") == {
        "route": "/risk/ex-ante",
        "params": {"ex_ante_window": "1Y", "exclude": "AAPL,MSFT"},
    }
    assert page_context("/risk/what-if?rank_weight=5&corr_a=X") == {
        "route": "/risk/what-if",
        "params": {"rank_weight": "5"},
    }


def test_labs_sends_its_view_and_the_edited_mix():
    context = page_context(
        "/labs?period=5Y&rebalance=monthly&ticker=VWCE.DE&weight=70&ticker=AAPL&weight=30"
        "&last_ticker=X&last_weight=1&remove=0"
    )

    assert context == {
        "route": "/labs",
        "params": {"period": "5Y", "rebalance": "monthly"},
        "mix": {"VWCE.DE": 70.0, "AAPL": 30.0},
    }


def test_labs_mix_keeps_only_rows_agent_accepts():
    context = page_context(
        "/labs?ticker=VWCE.DE&weight=70&ticker=bad%20one&weight=10&ticker=AAPL&weight=0"
        "&ticker=MSFT&weight=abc&ticker=NVDA&weight=-5&ticker=&weight=5&ticker=SAP.DE&weight="
        "&ticker=nan&weight=nan&ticker=INF&weight=inf"
    )

    assert context["mix"] == {"VWCE.DE": 70.0}


def test_labs_with_no_usable_row_sends_no_mix():
    assert page_context("/labs?ticker=bad%20one&weight=10") == {"route": "/labs"}


def test_labs_mix_is_capped_at_agents_limit():
    query = "&".join(f"ticker=T{i}&weight=1" for i in range(60))

    assert len(page_context(f"/labs?{query}")["mix"]) == 50


def test_long_values_are_cut_to_agents_limit():
    context = page_context("/portfolio?account=" + "a" * 300)

    assert context["account"] == "a" * 100


def test_blank_values_are_dropped():
    assert page_context("/risk?benchmark=&x=1") == {"route": "/risk"}


@pytest.mark.parametrize(
    "page",
    [
        "",
        "risk",
        "https://evil.com/risk",
        "//evil.com/risk",
        "/\\evil.com",
        "/risk\n",
        "javascript:alert(1)",
    ],
)
def test_anything_not_a_path_here_sends_no_context(page):
    assert page_context(page) is None


def test_an_unlisted_page_sends_only_its_route():
    """agent turns a route it doesn't know into "unknown page"; web sends no parameters for it."""
    assert page_context("/admin/mappings?q=x") == {"route": "/admin/mappings"}


@pytest.mark.parametrize(
    "page",
    [
        "/labs?period=5Y&risk_window=3Y&benchmark=IWDA.AS&rebalance=monthly&ticker=A&weight=1",
        "/transactions?account=main&from=a&to=b&type=c&ticker=d",
        "/risk/ex-ante?benchmark=X&ex_ante_window=1Y&exclude=A",
        "/risk/what-if?benchmark=X&ex_ante_window=1Y&rank_weight=3",
    ],
)
def test_every_context_fits_agents_schema(page):
    context = page_context(page)

    assert set(context) <= {"route", "params", "account", "mix"}
    assert len(context["route"]) <= 512
    params = context.get("params", {})
    assert len(params) <= 20
    assert all(_PARAM_KEY.match(k) and len(v) <= 100 for k, v in params.items())
    assert all(_TICKER.match(t) and w > 0 for t, w in context.get("mix", {}).items())
