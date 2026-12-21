"""GET /portfolio/contributions (CT-5): the summary tiles and the list of each contribution from
portfolio's GET /contributions, the note naming accounts estimated from net trades, and the
empty and error states. Amounts are neutral: a deposit isn't a gain, nor a withdrawal a loss.
Since CT-6 the page also carries the monthly chart: its frame, canvas, data island and scripts.

Like test_portfolio_page.py, it carries its own minimal fakes: only the call this page makes.
"""

import json
import re
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from web import settings as settings_module
from web.api.app import create_app
from web.api.deps import get_auth_client, get_portfolio_client
from web.auth_client.base import AuthResult, AuthUser
from web.auth_client.errors import SessionInvalid
from web.portfolio_client.base import (
    ContributionEvent,
    Contributions,
    ContributionSummary,
    MonthlyContribution,
)
from web.portfolio_client.errors import PortfolioUnavailable
from web.settings import Settings

SESSION_COOKIE = "stakehold_session=tok; Path=/; HttpOnly; SameSite=lax"
_EMPTY = Contributions(
    monthly=(),
    events=(),
    summary=ContributionSummary(
        total_net_eur=Decimal("0"),
        average_per_month_eur=Decimal("0"),
        months_with_contribution=0,
        longest_gap_months=0,
        last_contribution_date=None,
        last_contribution_amount_eur=None,
    ),
)


class FakeAuthClient:
    """Anonymous until `_logged_in` sets a result."""

    def __init__(self):
        self.validate_result: AuthResult | None = None

    async def validate_session(self, *, cookie_header):
        if self.validate_result is None:
            raise SessionInvalid("no session")
        return self.validate_result


class FakePortfolioClient:
    def __init__(self):
        self.contributions = _EMPTY
        self.error: Exception | None = None
        self.calls: list[tuple] = []

    async def get_contributions(self, *, user_id):
        self.calls.append(("get_contributions", user_id))
        if self.error:
            raise self.error
        return self.contributions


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
def client():
    fake_auth, fake_portfolio = FakeAuthClient(), FakePortfolioClient()
    app = create_app(_settings())
    app.dependency_overrides[get_auth_client] = lambda: fake_auth
    app.dependency_overrides[get_portfolio_client] = lambda: fake_portfolio
    with TestClient(app) as test_client:
        user = AuthUser(user_id="u1", email="ann@example.com", display_name="Ann")
        fake_auth.validate_result = AuthResult(user=user, set_cookie=SESSION_COOKIE)
        test_client.cookies.set("stakehold_session", "tok")
        yield test_client, fake_auth, fake_portfolio


def _event(day, label="ISA", amount="100.00", source="DEPOSITS"):
    return ContributionEvent(
        date=day, account_label=label, amount_eur=Decimal(amount), source=source
    )


def _with_history(fake, events, **summary):
    values = dict(
        total_net_eur=Decimal("1250.00"),
        average_per_month_eur=Decimal("104.17"),
        months_with_contribution=9,
        longest_gap_months=2,
        last_contribution_date=date(2026, 12, 1),
        last_contribution_amount_eur=Decimal("150.00"),
    )
    values.update(summary)
    fake.contributions = Contributions(
        monthly=tuple(
            MonthlyContribution(month=date(2026, m, 1), net_eur=Decimal("0")) for m in range(1, 13)
        ),
        events=tuple(events),
        summary=ContributionSummary(**values),
    )


def _page(test_client):
    response = test_client.get("/portfolio/contributions")
    assert response.status_code == 200
    return response.text


def _main(html):
    return re.search(r"<main[^>]*>(.*)</main>", html, re.S).group(1)


def _tiles(html):
    """{label: the tile's value text, tags stripped and whitespace collapsed}."""
    section = re.search(r'<section class="summary-tiles".*?</section>', html, re.S).group(0)
    tiles = re.findall(
        r'<p class="tile-label">(.*?)</p>\s*<p class="tile-value">(.*?)</p>', section, re.S
    )
    return {_text(label): _text(value) for label, value in tiles}


def _text(fragment):
    return " ".join(re.sub(r"<[^>]+>", " ", fragment).split())


def _rows(html):
    body = re.search(
        r'<table class="[^"]*contributions-table.*?<tbody[^>]*>(.*?)</tbody>', html, re.S
    )
    assert body, "no contributions table"
    return [
        [_text(cell) for cell in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body.group(1), re.S)
    ]


# --- access and nav ---------------------------------------------------------------------------


def test_anonymous_visitor_is_sent_to_login(client):
    test_client, fake_auth, _ = client
    fake_auth.validate_result = None

    response = test_client.get("/portfolio/contributions", follow_redirects=False)

    assert response.status_code in (302, 303)
    assert response.headers["location"].startswith("/login")


def test_asks_portfolio_for_the_users_contributions(client):
    test_client, _, fake_portfolio = client

    _page(test_client)

    assert fake_portfolio.calls == [("get_contributions", "u1")]


def test_portfolio_subnav_marks_contributions_current(client):
    test_client, _, _ = client

    html = _page(test_client)

    nav = re.search(r'<nav class="portfolio-subnav"[^>]*>(.*?)</nav>', html, re.S)
    assert nav, "no Portfolio sub-nav"
    assert '<a href="/portfolio">Holdings</a>' in nav.group(1)
    assert '<a href="/portfolio/contributions" aria-current="page">Contributions</a>' in nav.group(
        1
    )
    assert '<a href="/portfolio" aria-current="page">Portfolio</a>' in html


# --- tiles and list ---------------------------------------------------------------------------


def test_tiles_show_portfolios_summary(client):
    test_client, _, fake_portfolio = client
    _with_history(fake_portfolio, [_event(date(2026, 12, 1), amount="150.00")])

    tiles = _tiles(_page(test_client))

    assert tiles == {
        "Total contributed": "€1,250.00",
        "Average per month": "€104.17",
        "Months with a contribution": "9 of 12",
        "Longest gap": "2 months",
        "Last contribution": "2026-12-01 €150.00",
    }


def test_rows_are_newest_first_with_account_signed_amount_and_source(client):
    test_client, _, fake_portfolio = client
    _with_history(
        fake_portfolio,
        [
            _event(date(2026, 3, 2), "ISA", "500.00"),
            _event(date(2026, 4, 9), "Broker B", "-120.00", "NET_TRADES"),
        ],
    )

    assert _rows(_page(test_client)) == [
        ["2026-04-09", "Broker B", "−€120.00", "Net trades"],
        ["2026-03-02", "ISA", "+€500.00", "Deposits"],
    ]


def test_amounts_are_never_coloured_as_gains_or_losses(client):
    test_client, _, fake_portfolio = client
    _with_history(
        fake_portfolio,
        [_event(date(2026, 3, 2), amount="500.00"), _event(date(2026, 4, 9), amount="-120.00")],
        total_net_eur=Decimal("-20.00"),
    )

    main = _main(_page(test_client))

    assert not re.search(r'class="[^"]*\b(gain|loss)\b', main)


def test_source_is_a_neutral_badge(client):
    test_client, _, fake_portfolio = client
    _with_history(fake_portfolio, [_event(date(2026, 3, 2))])

    assert '<span class="badge">Deposits</span>' in _page(test_client)


def test_account_label_is_escaped(client):
    test_client, _, fake_portfolio = client
    _with_history(fake_portfolio, [_event(date(2026, 3, 2), "<b>ISA</b>", source="NET_TRADES")])

    html = _page(test_client)

    assert "<b>ISA</b>" not in html
    assert "&lt;b&gt;ISA&lt;/b&gt;" in html


# --- fallback note ----------------------------------------------------------------------------


def test_note_names_the_accounts_estimated_from_net_trades(client):
    test_client, _, fake_portfolio = client
    _with_history(
        fake_portfolio,
        [
            _event(date(2026, 3, 2), "ISA"),
            _event(date(2026, 3, 9), "Zeta", source="NET_TRADES"),
            _event(date(2026, 4, 9), "Broker B", source="NET_TRADES"),
        ],
    )

    note = re.search(r'<p class="contributions-note">(.*?)</p>', _page(test_client), re.S)

    assert note, "no net-trades note"
    assert "Broker B, Zeta" in _text(note.group(1))
    assert "ISA" not in _text(note.group(1))


def test_no_note_when_every_account_has_a_cash_ledger(client):
    test_client, _, fake_portfolio = client
    _with_history(fake_portfolio, [_event(date(2026, 3, 2))])

    assert "contributions-note" not in _page(test_client)


# --- monthly chart (CT-6) --------------------------------------------------------------------


def _chart_card(html):
    match = re.search(r"<h1>Contributions by month</h1>.*?</section>", html, re.S)
    assert match, "no chart card"
    return match.group(0)


def _with_months(fake, *nets):
    fake.contributions = Contributions(
        monthly=tuple(
            MonthlyContribution(month=date(2026, m, 1), net_eur=Decimal(net))
            for m, net in enumerate(nets, start=1)
        ),
        events=(_event(date(2026, 1, 5)),),
        summary=_EMPTY.summary,
    )


def test_chart_data_island_carries_each_months_net_and_running_total(client):
    test_client, _, fake_portfolio = client
    _with_months(fake_portfolio, "500.00", "0", "-120.50")

    card = _chart_card(_page(test_client))

    island = re.search(
        r'<script id="contributions-chart-data" type="application/json">(.*?)</script>',
        card,
        re.S,
    )
    assert island, "no chart data island"
    assert json.loads(island.group(1)) == {
        "months": ["2026-01", "2026-02", "2026-03"],
        "net_eur": [500.0, 0.0, -120.5],
        "cumulative_eur": [500.0, 500.0, 379.5],
    }


def test_chart_canvas_is_an_image_alone_in_its_sizing_frame(client):
    test_client, _, fake_portfolio = client
    _with_months(fake_portfolio, "100")

    card = _chart_card(_page(test_client))

    assert re.search(
        r'<div class="chart-frame">\s*<canvas id="contributions-chart" role="img" '
        r'aria-label="Net contributions per month, with the running total"></canvas>\s*</div>',
        card,
    )


def test_chart_note_keys_the_bars_and_line_in_words(client):
    test_client, _, fake_portfolio = client
    _with_months(fake_portfolio, "100")

    note = re.search(r'<p class="chart-note">(.*?)</p>', _chart_card(_page(test_client)), re.S)

    assert note, "no chart key"
    assert _text(note.group(1)) == (
        "Bars: net contributed each month (left axis). Line: running total (right axis)."
    )


def test_chart_scripts_load_chart_js_then_the_theme_then_the_chart(client):
    test_client, _, fake_portfolio = client
    _with_months(fake_portfolio, "100")

    html = _page(test_client)

    scripts = [
        s.split("?v=")[0] for s in re.findall(r'<script src="([^"]+)" defer></script>', html)
    ]
    chart_scripts = [
        s
        for s in scripts
        if s
        in (
            "/static/vendor/chart.min.js",
            "/static/chart_theme.js",
            "/static/contributions_chart.js",
        )
    ]
    assert chart_scripts == [
        "/static/vendor/chart.min.js",
        "/static/chart_theme.js",
        "/static/contributions_chart.js",
    ]


def test_chart_sits_between_the_tiles_and_the_list(client):
    test_client, _, fake_portfolio = client
    _with_months(fake_portfolio, "100")

    html = _page(test_client)

    tiles, chart, table = (
        html.index("summary-tiles"),
        html.index('id="contributions-chart"'),
        html.index("contributions-table"),
    )
    assert tiles < chart < table


@pytest.mark.parametrize("broken", [False, True])
def test_no_chart_on_the_empty_or_error_page(client, broken):
    test_client, _, fake_portfolio = client
    if broken:
        fake_portfolio.error = PortfolioUnavailable("down")

    html = _page(test_client)

    assert "contributions-chart" not in html
    assert "contributions_chart.js" not in html


# --- empty and error --------------------------------------------------------------------------


def test_no_contributions_shows_the_empty_state_and_no_tiles(client):
    test_client, _, _ = client

    html = _page(test_client)

    assert "No contributions yet" in html
    assert "summary-tiles" not in html
    assert "contributions-table" not in html


def test_portfolio_unreachable_shows_a_banner_never_the_empty_state(client):
    test_client, _, fake_portfolio = client
    fake_portfolio.error = PortfolioUnavailable("down")

    html = _page(test_client)

    assert 'data-kind="error"' in html
    assert "Couldn't load your contributions." in html
    assert "No contributions yet" not in html
    assert "summary-tiles" not in html
    assert "portfolio-subnav" in html
