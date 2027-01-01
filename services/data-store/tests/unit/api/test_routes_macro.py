from datetime import date
from decimal import Decimal

import pytest
from data_store import jobs
from data_store.api.app import create_app
from data_store.read_flows import MacroSeriesNotFound
from fastapi.testclient import TestClient

SERIES_PATH = "/macro/series/fred/CPIAUCSL"
RANGE = "region=US&start=2024-01-01&end=2024-12-31"

INFO = {
    "source": "fred",
    "code": "CPIAUCSL",
    "region": "US",
    "category": "inflation",
    "measure": "yoy_pct",
    "frequency": "monthly",
    "unit": "percent",
    "first_date": date(1948, 1, 1),
    "last_date": date(2024, 3, 1),
}
INFO_JSON = {**INFO, "first_date": "1948-01-01", "last_date": "2024-03-01"}


def test_lists_the_available_series(monkeypatch, client):
    monkeypatch.setattr(jobs, "get_macro_series_list", lambda: {"series": [INFO]})

    response = client.get("/macro/series")

    assert response.status_code == 200
    assert response.json() == {"series": [INFO_JSON]}


def test_nothing_stored_is_a_200_with_an_empty_list(monkeypatch, client):
    monkeypatch.setattr(jobs, "get_macro_series_list", lambda: {"series": []})

    response = client.get("/macro/series")

    assert response.status_code == 200
    assert response.json() == {"series": []}


def test_returns_one_series_with_values_as_exact_decimal_strings(monkeypatch, client):
    calls = []
    points = [{"date": date(2024, 1, 1), "value": Decimal("3.10000000")}]
    monkeypatch.setattr(
        jobs, "get_macro_series", lambda **kw: calls.append(kw) or {**INFO, "points": points}
    )

    response = client.get(f"{SERIES_PATH}?{RANGE}")

    assert response.status_code == 200
    assert response.json() == {
        **INFO_JSON,
        "points": [{"date": "2024-01-01", "value": "3.10000000"}],
    }
    assert calls == [
        {
            "source": "fred",
            "code": "CPIAUCSL",
            "region": "US",
            "start": date(2024, 1, 1),
            "end": date(2024, 12, 31),
        }
    ]


def test_an_empty_range_is_a_200_with_no_points(monkeypatch, client):
    monkeypatch.setattr(jobs, "get_macro_series", lambda **kw: {**INFO, "points": []})

    response = client.get(f"{SERIES_PATH}?{RANGE}")

    assert response.status_code == 200
    assert response.json() == {**INFO_JSON, "points": []}


def test_an_unknown_series_is_404(monkeypatch, client):
    def not_found(**kw):
        raise MacroSeriesNotFound("fred/TYPO/US")

    monkeypatch.setattr(jobs, "get_macro_series", not_found)

    response = client.get(f"/macro/series/fred/TYPO?{RANGE}")

    assert response.status_code == 404
    assert "fred/TYPO/US" in response.json()["detail"]


def test_start_after_end_is_400(client):
    response = client.get(f"{SERIES_PATH}?region=US&start=2024-02-01&end=2024-01-31")

    assert response.status_code == 400


@pytest.mark.parametrize(
    "query",
    [
        "start=2024-01-01&end=2024-12-31",
        "region=US&end=2024-12-31",
        "region=US&start=2024-01-01",
        "region=US&start=yesterday&end=2024-12-31",
        "region=ELEVENCHARS&start=2024-01-01&end=2024-12-31",
    ],
)
def test_a_missing_or_invalid_parameter_is_422(client, query):
    assert client.get(f"{SERIES_PATH}?{query}").status_code == 422


@pytest.mark.parametrize("path", ["/macro/series", f"{SERIES_PATH}?{RANGE}"])
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_a_missing_or_wrong_secret_is_401(monkeypatch, path, headers):
    # The real app, not the shared `client`, which bypasses the secret check.
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://user:pass@localhost/db",  # pragma: allowlist secret
    )
    monkeypatch.setenv("INTERNAL_API_SECRET", "s3cret")

    assert TestClient(create_app()).get(path, headers=headers).status_code == 401


def test_daily_ecb_yields_use_the_existing_series_routes(monkeypatch, client):
    info = dict(
        INFO,
        source="ecb",
        code="AAA_2Y",
        region="EA",
        category="yield",
        measure="level_pct",
        frequency="daily",
    )
    points = [{"date": date(2024, 1, 2), "value": Decimal("-0.12500000")}]
    monkeypatch.setattr(jobs, "get_macro_series_list", lambda: {"series": [info]})
    monkeypatch.setattr(jobs, "get_macro_series", lambda **kw: {**info, "points": points})
    assert client.get("/macro/series").json()["series"][0]["frequency"] == "daily"
    response = client.get("/macro/series/ecb/AAA_2Y?region=EA&start=2024-01-01&end=2024-01-03")
    assert response.json()["points"] == [{"date": "2024-01-02", "value": "-0.12500000"}]
