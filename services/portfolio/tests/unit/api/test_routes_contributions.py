from datetime import date
from decimal import Decimal
from uuid import UUID

from portfolio import jobs
from portfolio.contributions.base import ContributionSource

USER = UUID("00000000-0000-7000-8000-000000000001")


def test_contributions_route_returns_typed_payload(monkeypatch, client):
    calls = []

    def get_contributions(**kwargs):
        calls.append(kwargs)
        return {
            "monthly": [{"month": date(2026, 1, 1), "net_eur": Decimal("-1.2345")}],
            "events": [
                {
                    "date": date(2026, 1, 5),
                    "account_label": "My / account",
                    "amount_eur": Decimal("-1.2345"),
                    "source": ContributionSource.DEPOSITS,
                },
            ],
            "summary": {
                "total_net_eur": Decimal("-1.2345"),
                "average_per_month_eur": Decimal("-1.2345"),
                "months_with_contribution": 0,
                "longest_gap_months": 1,
                "last_contribution_date": None,
                "last_contribution_amount_eur": None,
            },
        }

    monkeypatch.setattr(jobs, "get_contributions", get_contributions)
    response = client.get("/contributions", params={"user_id": str(USER)})

    assert response.status_code == 200
    assert calls == [{"user_id": USER, "settings": client.app.state.settings}]
    assert response.json() == {
        "monthly": [{"month": "2026-01-01", "net_eur": "-1.2345"}],
        "events": [
            {
                "date": "2026-01-05",
                "account_label": "My / account",
                "amount_eur": "-1.2345",
                "source": "DEPOSITS",
            },
        ],
        "summary": {
            "total_net_eur": "-1.2345",
            "average_per_month_eur": "-1.2345",
            "months_with_contribution": 0,
            "longest_gap_months": 1,
            "last_contribution_date": None,
            "last_contribution_amount_eur": None,
        },
    }


def test_empty_contributions_route(monkeypatch, client):
    body = {
        "monthly": [],
        "events": [],
        "summary": {
            "total_net_eur": "0",
            "average_per_month_eur": "0",
            "months_with_contribution": 0,
            "longest_gap_months": 0,
            "last_contribution_date": None,
            "last_contribution_amount_eur": None,
        },
    }
    monkeypatch.setattr(jobs, "get_contributions", lambda **kwargs: body)
    response = client.get("/contributions", params={"user_id": str(USER)})
    assert response.status_code == 200
    assert response.json() == body
