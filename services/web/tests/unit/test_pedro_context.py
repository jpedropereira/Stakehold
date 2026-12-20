"""The page context sent with each message to Pedro (chat-ui.md, "Page context"; PD-25).

It says where the user is, from an allow-list per route, and nothing else: no figures, and no
parameter off the list. agent validates it again (PageContext, extra="forbid"), so anything here
that agent would refuse would cost the user their message.
"""

import math
import re

import pytest
from web.pedro_context import page_context

_PARAM_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_TICKER = re.compile(r"^[A-Z0-9.\-=^]{1,20}$")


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
    assert page_context("/risk/ex-ante?corr_a=AAPL&corr_b=MSFT&rank_by=x") == {
        "route": "/risk/ex-ante",
        "params": {"corr_a": "AAPL", "corr_b": "MSFT"},
    }
    assert page_context("/risk?corr_a=AAPL&candidate=X") == {"route": "/risk"}


def test_what_if_sends_the_candidate_and_the_ranking():
    """ "Is this candidate a good addition?" needs the candidate the page is evaluating."""
    assert page_context(
        "/risk/what-if?candidate=XYZ&candidate_weight=10&funding=pro_rata&rank_weight=5"
        "&rank_by=sigma_p&corr_a=X"
    ) == {
        "route": "/risk/what-if",
        "params": {
            "candidate": "XYZ",
            "candidate_weight": "10",
            "funding": "pro_rata",
            "rank_weight": "5",
            "rank_by": "sigma_p",
        },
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


# The mix sent is the one Labs backtests (api/labs.py): the edit when every row passes Labs'
# checks, otherwise the mix the table kept showing (`last_*`), otherwise none, sent as empty.
_LAST = "&last_ticker=IWDA.AS&last_weight=75&last_ticker=VWRL.AS&last_weight=25"


@pytest.mark.parametrize(
    "rows",
    [
        "ticker=IWDA.AS&weight=abc&ticker=VWRL.AS&weight=25",
        "ticker=bad%20one&weight=10&ticker=VWRL.AS&weight=25",
        "ticker=VWRL.AS&weight=0",
        "ticker=VWRL.AS&weight=-5",
        "ticker=VWRL.AS&weight=",
        "ticker=&weight=5&ticker=VWRL.AS&weight=25",
        "ticker=VWRL.AS&weight=nan",
        "ticker=VWRL.AS&weight=snan",
        "ticker=VWRL.AS&weight=1e400",
        "ticker=VWRL.AS&weight=1e-400",
        "ticker=vwrl.as&weight=60&ticker=VWRL.AS&weight=40",
    ],
)
def test_an_edit_with_an_error_sends_the_mix_labs_still_shows(rows):
    """Labs doesn't send a form with errors: it backtests the mix the table showed before. A
    weight agent can't take as a float (1e400 is inf, 1e-400 is 0) and a ticker repeated in
    another case (Labs matches tickers in any case) count as errors here too."""
    context = page_context(f"/labs?{rows}{_LAST}")

    assert context["mix"] == {"IWDA.AS": 75.0, "VWRL.AS": 25.0}


def test_an_edit_with_an_error_and_no_earlier_mix_sends_an_empty_mix():
    assert page_context("/labs?ticker=bad%20one&weight=10") == {"route": "/labs", "mix": {}}


def test_an_unusable_earlier_mix_sends_an_empty_mix():
    page = "/labs?ticker=VWRL.AS&weight=abc&last_ticker=bad%20one&last_weight=10"

    assert page_context(page)["mix"] == {}


def test_a_mix_with_every_row_cleared_sends_an_empty_mix():
    """`?ticker=` is an edited, empty mix: Labs shows no backtest, not the holdings."""
    assert page_context(f"/labs?ticker=&weight={_LAST}") == {"route": "/labs", "mix": {}}


def test_labs_mix_uppercases_tickers_as_labs_matches_any_case():
    context = page_context("/labs?ticker=vwce.de&weight=60&ticker=AGGH&weight=40")

    assert context["mix"] == {"VWCE.DE": 60.0, "AGGH": 40.0}


def test_a_path_longer_than_agents_limit_sends_no_context():
    assert page_context("/" + "a" * 512) is None
    assert page_context("/" + "a" * 511) == {"route": "/" + "a" * 511}


def test_the_default_labs_view_sends_no_mix():
    """No `ticker` key is the default mix, the holdings: Pedro reads those himself."""
    assert page_context("/labs?last_ticker=A&last_weight=1") == {"route": "/labs"}


def test_a_mix_of_fifty_assets_is_sent_and_one_over_labs_limit_is_an_error():
    fifty = "&".join(f"ticker=T{i}&weight=1" for i in range(50))

    assert len(page_context(f"/labs?{fifty}")["mix"]) == 50
    assert page_context(f"/labs?{fifty}&ticker=T50&weight=1{_LAST}")["mix"] == {
        "IWDA.AS": 75.0,
        "VWRL.AS": 25.0,
    }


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
        "/risk/what-if?benchmark=X&ex_ante_window=1Y&rank_weight=3&candidate=A&rank_by=b",
        "/risk/ex-ante?corr_a=A&corr_b=B",
        "/labs?ticker=a&weight=1e400&ticker=b&weight=1e-400&ticker=c&weight=2",
    ],
)
def test_every_context_fits_agents_schema(page):
    context = page_context(page)

    assert set(context) <= {"route", "params", "account", "mix"}
    assert len(context["route"]) <= 512
    params = context.get("params", {})
    assert len(params) <= 20
    assert all(_PARAM_KEY.match(k) and len(v) <= 100 for k, v in params.items())
    assert all(
        _TICKER.match(t) and math.isfinite(w) and w > 0 for t, w in context.get("mix", {}).items()
    )


_TRACKED = ["VWCE.DE", "IWDA.AS", "^GSPC", "EURUSD=X"]


def test_an_edit_with_an_untracked_ticker_sends_the_mix_labs_still_shows():
    page = f"/labs?ticker=NOPE&weight=60&ticker=VWCE.DE&weight=40{_LAST}"

    assert page_context(page, _TRACKED)["mix"] == {"IWDA.AS": 75.0, "VWRL.AS": 25.0}


def test_without_the_tracked_list_any_ticker_passes_as_on_labs():
    assert page_context("/labs?ticker=NOPE&weight=60", None)["mix"] == {"NOPE": 60.0}


def test_an_empty_tracked_list_is_not_an_unavailable_one():
    assert page_context("/labs?ticker=VWCE.DE&weight=60", [])["mix"] == {}


def test_index_and_currency_tickers_are_sent():
    """Every symbol data-store can track (`^`, `=`, up to 20 characters)."""
    page = "/labs?ticker=%5Egspc&weight=60&ticker=EURUSD%3DX&weight=40"

    assert page_context(page, _TRACKED)["mix"] == {"^GSPC": 60.0, "EURUSD=X": 40.0}


@pytest.mark.parametrize("weight", ["1e1000000", "1e999999", "1e-1000010"])
def test_a_weight_too_large_or_small_to_compute_is_an_error_not_a_crash(weight):
    page = f"/labs?ticker=VWCE.DE&weight={weight}{_LAST}"

    assert page_context(page)["mix"] == {"IWDA.AS": 75.0, "VWRL.AS": 25.0}
    last = f"/labs?ticker=&weight=1&last_ticker=VWCE.DE&last_weight={weight}"
    assert page_context(last)["mix"] == {}
