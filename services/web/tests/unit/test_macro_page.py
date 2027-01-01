"""GET /macro: US and euro-area growth and inflation charts (MC-3) and the snapshot tiles (MC-7),
read from data-store.

Carries its own minimal fakes, like test_glossary_page.py: only what this one page touches. The
page never calls portfolio, so its fake fails any call."""

import json
import logging
import re
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from web import settings as settings_module
from web.api.app import create_app
from web.api.deps import get_auth_client, get_datastore_client, get_portfolio_client
from web.auth_client.base import AuthResult, AuthUser
from web.auth_client.errors import SessionInvalid
from web.datastore_client.base import MacroPoint, MacroSeries
from web.datastore_client.errors import (
    DataStoreNotConfigured,
    DataStoreUnavailable,
    MacroSeriesNotFound,
)
from web.settings import Settings

SESSION_COOKIE = "stakehold_session=tok; Path=/; HttpOnly; SameSite=lax"


class FakeAuthClient:
    def __init__(self):
        self.validate_result: AuthResult | None = None

    async def validate_session(self, *, cookie_header):
        if self.validate_result is None:
            raise SessionInvalid("no session")
        return self.validate_result


class UnusablePortfolioClient:
    def __getattr__(self, name):
        raise AssertionError(f"/macro called the portfolio service ({name})")


def _series(source, code, region, frequency, points):
    return MacroSeries(
        source=source,
        code=code,
        region=region,
        category="growth" if frequency == "quarterly" else "inflation",
        measure="yoy_pct",
        frequency=frequency,
        unit="percent",
        first_date=points[0][0] if points else date(2000, 1, 1),
        last_date=points[-1][0] if points else date(2000, 1, 1),
        points=tuple(MacroPoint(d, Decimal(v)) for d, v in points),
    )


def _default_series():
    quarters = [(date(2026, 4, 1), "2.0"), (date(2026, 7, 1), "2.4")]
    months = [(date(2026, 9, 1), "2.9"), (date(2026, 10, 1), "3.1")]
    return {
        ("fred", "GDPC1", "US"): _series("fred", "GDPC1", "US", "quarterly", quarters),
        ("eurostat", "namq_10_gdp", "EA"): _series(
            "eurostat", "namq_10_gdp", "EA", "quarterly", [(date(2026, 7, 1), "1.3")]
        ),
        ("fred", "CPIAUCSL", "US"): _series("fred", "CPIAUCSL", "US", "monthly", months),
        ("eurostat", "prc_hicp_minr", "EA"): _series(
            "eurostat", "prc_hicp_minr", "EA", "monthly", [(date(2026, 10, 1), "2.1")]
        ),
        # Rising over 3 months, and up 0.3 on the year.
        ("fred", "CPILFESL", "US"): _series(
            "fred",
            "CPILFESL",
            "US",
            "monthly",
            [(date(2025, 11, 1), "2.6"), (date(2026, 8, 1), "2.4"), (date(2026, 11, 1), "2.9")],
        ),
        # Steady, with no figure a year earlier.
        ("eurostat", "prc_hicp_minr_core", "EA"): _series(
            "eurostat",
            "prc_hicp_minr_core",
            "EA",
            "monthly",
            [(date(2026, 8, 1), "2.4"), (date(2026, 11, 1), "2.4")],
        ),
        # Easing.
        ("fred", "UNRATE", "US"): _series(
            "fred",
            "UNRATE",
            "US",
            "monthly",
            [(date(2025, 11, 1), "4.5"), (date(2026, 8, 1), "4.3"), (date(2026, 11, 1), "4.0")],
        ),
        # Too short to compare.
        ("eurostat", "une_rt_m", "EA"): _series(
            "eurostat", "une_rt_m", "EA", "monthly", [(date(2026, 10, 1), "6.6")]
        ),
    }


class FakeDataStoreClient:
    configured = True

    def __init__(self):
        # (source, code, region) -> a MacroSeries, or an exception to raise.
        self.results = _default_series()
        self.calls = []

    async def get_macro_series(self, *, source, code, region, start, end):
        self.calls.append((source, code, region, start, end))
        result = self.results[(source, code, region)]
        if isinstance(result, Exception):
            raise result
        return result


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
    fake_auth, fake_data_store = FakeAuthClient(), FakeDataStoreClient()
    app = create_app(_settings())
    app.dependency_overrides[get_auth_client] = lambda: fake_auth
    app.dependency_overrides[get_portfolio_client] = lambda: UnusablePortfolioClient()
    app.dependency_overrides[get_datastore_client] = lambda: fake_data_store
    with TestClient(app) as test_client:
        yield test_client, fake_auth, fake_data_store


def _log_in(fake_auth, test_client):
    user = AuthUser(user_id="u1", email="ann@example.com", display_name="Ann")
    fake_auth.validate_result = AuthResult(user=user, set_cookie=SESSION_COOKIE)
    test_client.cookies.set("stakehold_session", "tok")


def _island(html, data_id):
    match = re.search(rf'<script id="{data_id}" type="application/json">(.*?)</script>', html)
    assert match, f"no data island {data_id}"
    return json.loads(match.group(1))


def _get(client):
    test_client, fake_auth, fake_data_store = client
    _log_in(fake_auth, test_client)
    return test_client.get("/macro"), fake_data_store


def test_anonymous_visitor_is_sent_to_login(client):
    test_client, _, fake_data_store = client

    response = test_client.get("/macro", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert fake_data_store.calls == []


def test_fetches_each_series_whole_and_once(client):
    response, fake_data_store = _get(client)

    assert response.status_code == 200
    asked = sorted(call[:3] for call in fake_data_store.calls)
    assert asked == sorted(_default_series())
    for _, _, _, start, end in fake_data_store.calls:
        assert start == date(1900, 1, 1)
        assert end >= date(2026, 12, 1)


def test_renders_both_charts_with_their_data_islands(client):
    response, _ = _get(client)
    html = response.text

    assert '<canvas id="macro-growth-chart" data-macro="macro-growth-data"' in html
    assert '<canvas id="macro-inflation-chart" data-macro="macro-inflation-data"' in html
    growth = _island(html, "macro-growth-data")
    assert growth["dates"] == ["2026-04-01", "2026-07-01"]
    assert growth["series"][1] == {"region": "EA", "label": "Euro area", "values": [None, 1.3]}
    assert _island(html, "macro-inflation-data")["target"] == 2.0
    assert "/static/macro_chart.js" in html
    assert "/static/chart_theme.js" in html


def test_shows_the_region_and_range_switches(client):
    html = _get(client)[0].text

    assert 'aria-label="Region"' in html
    assert 'data-macro-region="both" aria-pressed="true"' in html
    assert 'data-macro-region="EA" aria-pressed="false"' in html
    assert 'aria-label="Range"' in html
    assert 'data-macro-range="10y" aria-pressed="true"' in html
    assert 'data-macro-range="max" aria-pressed="false"' in html


def test_the_summary_gives_each_regions_latest_figure_in_mono(client):
    html = _get(client)[0].text

    assert '<span class="mono">2.4%</span>' in html
    assert '<span class="mono">Q3 2026</span>' in html
    assert '<span class="mono">3.1%</span>' in html
    assert '<span class="mono">Oct 2026</span>' in html


def _text(fragment):
    return " ".join(re.sub(r"<[^>]+>", " ", fragment).split())


def _snapshot(html):
    match = re.search(r'<section id="macro-snapshot".*?</section>', html, re.S)
    assert match, "no snapshot section"
    return match.group(0)


def _tiles(html):
    """Each tile's visible text, in page order: the US four, then the euro area's."""
    return [_text(part) for part in _snapshot(html).split('<div class="tile">')[1:]]


def test_the_snapshot_has_a_tile_per_series_with_its_trend_period_and_release(client):
    tiles = _tiles(_get(client)[0].text)

    assert len(tiles) == 8
    assert tiles[1] == (
        "Core inflation 2.9% Rising +0.5 pts over 3 months +0.3 pts over 12 months "
        "Nov 2026 · CPI, BLS"
    )
    assert tiles[3].startswith("Unemployment 4.0% Easing −0.3 pts over 3 months")
    assert "Steady 0.0 pts over 3 months — over 12 months" in tiles[5]


def test_a_tile_with_too_little_history_says_there_is_no_comparison(client):
    tile = _tiles(_get(client)[0].text)[7]

    assert tile.startswith("Unemployment 6.6% No 3-month comparison — over 3 months")


def test_a_failed_tile_says_so_and_the_others_still_show(client):
    client[2].results[("fred", "CPILFESL", "US")] = DataStoreUnavailable("timeout")

    tiles = _tiles(_get(client)[0].text)

    assert tiles[1] == "Core inflation Couldn&#39;t be loaded."
    assert tiles[3].startswith("Unemployment 4.0%")


def test_the_snapshot_states_its_rule_and_sets_figures_in_mono_without_gain_or_loss(client):
    snapshot = _snapshot(_get(client)[0].text)

    assert "less than 0.2 pts" in _text(snapshot)
    assert '<span class="mono">+0.5 pts</span>' in snapshot
    assert '<span class="mono">Nov 2026</span>' in snapshot
    assert "gain" not in snapshot
    assert "loss" not in snapshot


def test_the_chart_switches_come_after_the_snapshot_they_do_not_control(client):
    html = _get(client)[0].text

    assert html.index('id="macro-snapshot"') < html.index('class="chart-controls"')
    assert html.index('class="chart-controls"') < html.index('id="macro-growth"')


def test_the_nav_marks_macro_current(client):
    html = _get(client)[0].text

    assert '<a href="/macro" aria-current="page">Macro</a>' in html


def test_the_nav_links_macro_from_other_pages(client):
    test_client, fake_auth, _ = client
    _log_in(fake_auth, test_client)

    html = test_client.get("/glossary").text

    assert '<a href="/macro">Macro</a>' in html


def test_one_region_failing_is_a_note_and_the_other_still_charts(client):
    client[2].results[("eurostat", "namq_10_gdp", "EA")] = DataStoreUnavailable("timeout")

    html = _get(client)[0].text

    assert "Euro-area growth couldn&#39;t be loaded." in html
    assert [s["region"] for s in _island(html, "macro-growth-data")["series"]] == ["US"]


def test_a_series_data_store_has_no_rates_for_is_no_data_yet(client):
    client[2].results[("fred", "CPIAUCSL", "US")] = MacroSeriesNotFound("x")

    html = _get(client)[0].text

    assert "No US inflation data yet." in html


def test_when_data_store_returns_nothing_each_chart_says_so_with_no_canvas(client):
    for key, series in list(client[2].results.items()):
        client[2].results[key] = _series(*key, series.frequency, [])

    response, _ = _get(client)

    assert response.status_code == 200
    assert "No growth data yet." in response.text
    assert "No inflation data yet." in response.text
    assert response.text.count("No data yet.") == 8
    assert "<canvas" not in response.text


def test_when_every_call_fails_each_chart_says_it_couldnt_be_loaded(client):
    for key in client[2].results:
        client[2].results[key] = DataStoreUnavailable("down")

    response, _ = _get(client)

    assert response.status_code == 200
    assert "Growth couldn&#39;t be loaded." in response.text
    assert "Inflation couldn&#39;t be loaded." in response.text
    assert response.text.count("Couldn&#39;t be loaded.") == 8
    assert "<canvas" not in response.text


def test_not_configured_says_the_macro_data_isnt_set_up(client):
    client[2].configured = False

    response, fake_data_store = _get(client)

    assert fake_data_store.calls == []
    assert response.status_code == 200
    assert "Macro data isn't set up" in response.text
    assert "<canvas" not in response.text
    assert 'aria-label="Region"' not in response.text
    assert 'class="tile"' not in response.text


def test_logs_the_start_each_series_and_a_summary(client, caplog):
    client[2].results[("eurostat", "namq_10_gdp", "EA")] = DataStoreUnavailable("timeout")
    client[2].results[("fred", "CPIAUCSL", "US")] = MacroSeriesNotFound("x")

    with caplog.at_level(logging.INFO, logger="web.api.macro"):
        _get(client)

    messages = [r.getMessage() for r in caplog.records if r.name == "web.api.macro"]
    assert messages[0] == "macro: fetching 8 series."
    assert "macro: fred/GDPC1/US: 2 point(s)." in messages
    assert "macro: fred/CPIAUCSL/US: no stored series." in messages
    assert any(m.startswith("macro: eurostat/namq_10_gdp/EA: failed (") for m in messages)
    assert messages[-1] == "macro: 6 series with points, 1 with none, 1 failed."
    failed = [r for r in caplog.records if "failed (" in r.getMessage()]
    assert failed[0].levelno == logging.WARNING


def test_a_not_configured_error_from_a_call_is_the_same_page(client):
    for key in client[2].results:
        client[2].results[key] = DataStoreNotConfigured("unset")

    response, _ = _get(client)

    assert "Macro data isn't set up" in response.text


def test_logs_not_configured_once(client, caplog):
    client[2].configured = False

    with caplog.at_level(logging.INFO, logger="web.api.macro"):
        _get(client)

    messages = [r.getMessage() for r in caplog.records if r.name == "web.api.macro"]
    assert messages == ["macro: data-store not configured, nothing fetched."]
