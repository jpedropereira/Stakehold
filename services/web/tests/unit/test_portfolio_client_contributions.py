"""HttpPortfolioClient.get_contributions: portfolio's GET /contributions (CT-2) -- the request it
sends, how the monthly totals, events and summary are parsed, and which failures become which
error. The JSON is written out in the shape portfolio's ContributionsResponse serves."""

from datetime import date
from decimal import Decimal

import httpx
import pytest
from web.portfolio_client.base import (
    ContributionEvent,
    Contributions,
    ContributionSummary,
    MonthlyContribution,
)
from web.portfolio_client.errors import InvalidPortfolioRequest, PortfolioUnavailable
from web.portfolio_client.http_client import HttpPortfolioClient

pytestmark = pytest.mark.anyio

INTERNAL_SECRET = "test-secret"  # pragma: allowlist secret
USER_ID = "11111111-1111-1111-1111-111111111111"


def _client(handler) -> HttpPortfolioClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(base_url="http://portfolio.internal", transport=transport)
    return HttpPortfolioClient(http_client, INTERNAL_SECRET)


def _month(month="2026-01-01", **changes):
    return {"month": month, "net_eur": "1500.00", **changes}


def _event(event_date="2026-01-05", **changes):
    return {
        "date": event_date,
        "account_label": "Main",
        "amount_eur": "1000.00",
        "source": "DEPOSITS",
        **changes,
    }


def _summary(**changes):
    return {
        "total_net_eur": "1500.00",
        "average_per_month_eur": "1500.00",
        "months_with_contribution": 1,
        "longest_gap_months": 0,
        "last_contribution_date": "2026-01-20",
        "last_contribution_amount_eur": "500.00",
        **changes,
    }


def _body(monthly=None, events=None, summary=None):
    return {
        "monthly": [_month()] if monthly is None else monthly,
        "events": [_event()] if events is None else events,
        "summary": _summary() if summary is None else summary,
    }


async def test_get_contributions_calls_the_endpoint_and_parses_the_response():
    captured = {}
    body = _body(
        events=[
            _event("2026-01-05"),
            _event(
                "2026-01-20",
                account_label="Trading",
                amount_eur="500.00",
                source="NET_TRADES",
            ),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["params"] = dict(request.url.params)
        captured["secret"] = request.headers.get("X-Internal-Secret")
        return httpx.Response(200, json=body)

    result = await _client(handler).get_contributions(user_id=USER_ID)

    assert captured == {
        "method": "GET",
        "path": "/contributions",
        "params": {"user_id": USER_ID},
        "secret": INTERNAL_SECRET,
    }
    assert result == Contributions(
        monthly=(MonthlyContribution(month=date(2026, 1, 1), net_eur=Decimal("1500")),),
        events=(
            ContributionEvent(
                date=date(2026, 1, 5),
                account_label="Main",
                amount_eur=Decimal("1000"),
                source="DEPOSITS",
            ),
            ContributionEvent(
                date=date(2026, 1, 20),
                account_label="Trading",
                amount_eur=Decimal("500"),
                source="NET_TRADES",
            ),
        ),
        summary=ContributionSummary(
            total_net_eur=Decimal("1500"),
            average_per_month_eur=Decimal("1500"),
            months_with_contribution=1,
            longest_gap_months=0,
            last_contribution_date=date(2026, 1, 20),
            last_contribution_amount_eur=Decimal("500"),
        ),
    )


async def test_get_contributions_keeps_portfolios_order():
    body = _body(
        monthly=[_month("2026-02-01"), _month("2026-01-01")],
        events=[_event("2026-02-03"), _event("2026-01-05")],
    )
    client = _client(lambda request: httpx.Response(200, json=body))

    result = await client.get_contributions(user_id=USER_ID)

    assert [m.month for m in result.monthly] == [date(2026, 2, 1), date(2026, 1, 1)]
    assert [e.date for e in result.events] == [date(2026, 2, 3), date(2026, 1, 5)]


async def test_get_contributions_keeps_a_negative_withdrawal_amount():
    body = _body(events=[_event(amount_eur="-250.00")], monthly=[_month(net_eur="-250.00")])
    client = _client(lambda request: httpx.Response(200, json=body))

    result = await client.get_contributions(user_id=USER_ID)

    assert result.events[0].amount_eur == Decimal("-250")
    assert result.monthly[0].net_eur == Decimal("-250")


async def test_get_contributions_with_no_contributions_yet():
    body = _body(
        monthly=[],
        events=[],
        summary=_summary(
            total_net_eur="0",
            average_per_month_eur="0",
            months_with_contribution=0,
            longest_gap_months=0,
            last_contribution_date=None,
            last_contribution_amount_eur=None,
        ),
    )
    client = _client(lambda request: httpx.Response(200, json=body))

    assert await client.get_contributions(user_id=USER_ID) == Contributions(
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


async def test_get_contributions_rejected_request_raises_invalid_portfolio_request():
    client = _client(lambda request: httpx.Response(422, json={"detail": "bad user_id"}))

    with pytest.raises(InvalidPortfolioRequest):
        await client.get_contributions(user_id="not-a-uuid")


async def test_get_contributions_server_error_raises_portfolio_unavailable():
    client = _client(lambda request: httpx.Response(500, json={"detail": "boom"}))

    with pytest.raises(PortfolioUnavailable):
        await client.get_contributions(user_id=USER_ID)


async def test_get_contributions_unreachable_portfolio_raises_portfolio_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(PortfolioUnavailable):
        await _client(handler).get_contributions(user_id=USER_ID)


def _without(d, key):
    return {k: v for k, v in d.items() if k != key}


@pytest.mark.parametrize(
    "body",
    [
        pytest.param([], id="body-is-a-list"),
        pytest.param(_without(_body(), "monthly"), id="missing-monthly"),
        pytest.param(_without(_body(), "events"), id="missing-events"),
        pytest.param(_without(_body(), "summary"), id="missing-summary"),
        pytest.param(_body(monthly=[_without(_month(), "net_eur")]), id="month-missing-a-field"),
        pytest.param(_body(monthly=[_month("not-a-date")]), id="bad-month"),
        pytest.param(_body(events=[_without(_event(), "account_label")]), id="event-no-label"),
        pytest.param(_body(events=[_event(account_label=7)]), id="event-label-not-a-string"),
        pytest.param(_body(events=[_event(amount_eur="lots")]), id="non-numeric-decimal"),
        pytest.param(_body(events=[_event(amount_eur=None)]), id="null-amount"),
        pytest.param(_body(events=[_event("not-a-date")]), id="bad-event-date"),
        pytest.param(_body(events=[_event(source="DIVIDENDS")]), id="unknown-source"),
        pytest.param(
            _body(summary=_without(_summary(), "last_contribution_date")),
            id="summary-missing-a-nullable-field",
        ),
        pytest.param(_body(summary=_summary(months_with_contribution=True)), id="bool-for-an-int"),
        pytest.param(_body(summary=_summary(longest_gap_months="0")), id="string-for-an-int"),
        pytest.param(_body(summary=_summary(total_net_eur=None)), id="null-total"),
    ],
)
async def test_get_contributions_malformed_body_raises_portfolio_unavailable(body):
    client = _client(lambda request: httpx.Response(200, json=body))

    with pytest.raises(PortfolioUnavailable):
        await client.get_contributions(user_id=USER_ID)


async def test_get_contributions_non_json_body_raises_portfolio_unavailable():
    client = _client(lambda request: httpx.Response(200, text="<html>oops</html>"))

    with pytest.raises(PortfolioUnavailable):
        await client.get_contributions(user_id=USER_ID)
