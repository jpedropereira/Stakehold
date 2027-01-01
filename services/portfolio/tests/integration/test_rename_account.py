"""PATCH /accounts against a real Postgres, through a real create_app(): what proves that a
rename carries the account's transactions, positions and returns with it (they reference the
account by id), that the (user_id, account_label) unique index and the label checks map to
409 and 422 rather than a 500, and that another user's account is out of reach. Also covers the
same label checks on POST /accounts, which used to send a too-long label to the database.

data-store isn't configured here, so return_snapshots rows are inserted directly rather than
produced by a returns rebuild.
"""

import os
import uuid

import pytest
from fastapi.testclient import TestClient
from portfolio.api.app import create_app
from portfolio.settings import Settings

pytestmark = pytest.mark.integration

_SECRET = "integration-test-secret"  # pragma: allowlist secret
_ISIN = "IE00B4L5Y983"
_HEADERS = {"X-Internal-Secret": _SECRET}


@pytest.fixture(autouse=True)
def _ticker_mappings(seed_mapping):
    seed_mapping("ISIN", _ISIN, "IWDA.AS")


@pytest.fixture
def client():
    settings = Settings(
        database_url=os.environ["PORTFOLIO_DATABASE_URL"],
        admin_database_url=os.environ["APP_POSTGRES_ADMIN_DATABASE_URL"],
        datastore_api_url=None,
        internal_api_secret=None,
        api_internal_secret=_SECRET,
        api_host="0.0.0.0",  # noqa
        api_port=8002,
    )
    return TestClient(create_app(settings))


def _create(client, user_id, label="main", broker="acme"):
    return client.post(
        "/accounts",
        json={"user_id": str(user_id), "broker": broker, "account_label": label},
        headers=_HEADERS,
    )


def _add_buy(client, user_id, ref, label="main"):
    response = client.post(
        "/transactions",
        json={
            "user_id": str(user_id),
            "account_label": label,
            "broker_transaction_ref": ref,
            "transaction_type": "BUY",
            "trade_datetime": "2026-01-05T10:00:00+00:00",
            "native_amount": "-950.00",
            "native_currency": "EUR",
            "instrument_identifier": _ISIN,
            "instrument_identifier_kind": "ISIN",
            "quantity": "10",
            "price": "95.00",
        },
        headers=_HEADERS,
    )
    assert response.status_code == 201


def _seed_return(pg_connect, user_id, label="main"):
    with pg_connect() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO return_snapshots (account_id, canonical_ticker, price_date, quantity, "
            "market_value_native, market_value_eur, cost_basis_eur, unrealized_return_eur) "
            "SELECT id, 'IWDA.AS', '2026-01-06', 10, 1000, 1000, 950, 50 FROM accounts "
            "WHERE user_id = %s AND account_label = %s",
            (user_id, label),
        )


def _rename(client, user_id, label, new_label):
    return client.patch(
        "/accounts",
        json={"user_id": str(user_id), "account_label": label, "new_account_label": new_label},
        headers=_HEADERS,
    )


def _get(client, path, user_id, label):
    return client.get(
        path, params={"user_id": str(user_id), "account_label": label}, headers=_HEADERS
    )


def _labels(client, user_id):
    response = client.get("/accounts", params={"user_id": str(user_id)}, headers=_HEADERS)
    return [(a["account_label"], a["broker"]) for a in response.json()]


# --- renaming ---

# Every read keyed by the label: each must find the same rows under the new one.
_PATHS = ("/transactions", "/positions", "/returns")


def test_renaming_an_account_carries_its_transactions_positions_and_returns(client, pg_connect):
    user_id = uuid.uuid4()
    assert _create(client, user_id, "main").status_code == 201
    _add_buy(client, user_id, "buy-1")
    _seed_return(pg_connect, user_id)
    before = {path: _get(client, path, user_id, "main").json() for path in _PATHS}

    response = _rename(client, user_id, "main", "long-term")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "accounts_renamed": 1}
    assert _labels(client, user_id) == [("long-term", "acme")]
    for path in _PATHS:
        assert _get(client, path, user_id, "long-term").json() == before[path]
        assert before[path]  # something was there to follow the rename
        assert _get(client, path, user_id, "main").status_code == 404


def test_a_renamed_accounts_old_label_is_free_to_use_again(client):
    user_id = uuid.uuid4()
    _create(client, user_id, "main")
    _rename(client, user_id, "main", "long-term")

    assert _create(client, user_id, "main").status_code == 201
    assert sorted(_labels(client, user_id)) == [("long-term", "acme"), ("main", "acme")]


def test_renaming_to_the_same_label_is_nothing_to_do(client):
    user_id = uuid.uuid4()
    _create(client, user_id, "main")

    response = _rename(client, user_id, "main", "  main ")

    assert response.status_code == 200
    assert response.json() == {"status": "nothing_to_do", "accounts_renamed": 0}


def test_the_new_label_is_stored_without_surrounding_whitespace(client):
    user_id = uuid.uuid4()
    _create(client, user_id, "main")

    _rename(client, user_id, "main", "  long-term  ")

    assert _labels(client, user_id) == [("long-term", "acme")]


@pytest.mark.parametrize("other_broker", ["acme", "globex"])
def test_renaming_onto_a_label_another_of_the_users_accounts_has_is_a_409(client, other_broker):
    user_id = uuid.uuid4()
    _create(client, user_id, "main")
    _create(client, user_id, "taken", broker=other_broker)

    response = _rename(client, user_id, "main", "taken")

    assert response.status_code == 409
    assert sorted(_labels(client, user_id)) == [("main", "acme"), ("taken", other_broker)]


@pytest.mark.parametrize("label", ["", "   ", "x" * 101])
def test_renaming_to_a_blank_or_too_long_label_is_a_422(client, label):
    user_id = uuid.uuid4()
    _create(client, user_id, "main")

    response = _rename(client, user_id, "main", label)

    assert response.status_code == 422
    assert _labels(client, user_id) == [("main", "acme")]


def test_renaming_an_unknown_account_is_a_404(client):
    assert _rename(client, uuid.uuid4(), "nope", "new").status_code == 404


def test_another_users_account_cannot_be_renamed(client):
    owner, other = uuid.uuid4(), uuid.uuid4()
    _create(client, owner, "main")

    response = _rename(client, other, "main", "mine-now")

    assert response.status_code == 404
    assert _labels(client, owner) == [("main", "acme")]


def test_a_label_another_user_has_is_free_to_rename_to(client):
    owner, other = uuid.uuid4(), uuid.uuid4()
    _create(client, owner, "shared")
    _create(client, other, "main")

    assert _rename(client, other, "main", "shared").status_code == 200
    assert _labels(client, owner) == [("shared", "acme")]


# --- the same checks on creating an account ---


@pytest.mark.parametrize("label", ["", "   ", "x" * 101])
def test_creating_an_account_with_a_blank_or_too_long_label_is_a_422(client, label):
    user_id = uuid.uuid4()

    assert _create(client, user_id, label).status_code == 422
    assert _labels(client, user_id) == []


def test_creating_an_account_stores_the_label_without_surrounding_whitespace(client):
    user_id = uuid.uuid4()

    assert _create(client, user_id, "  main  ").status_code == 201
    assert _labels(client, user_id) == [("main", "acme")]
