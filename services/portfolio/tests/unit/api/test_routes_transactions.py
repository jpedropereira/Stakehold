import uuid
from datetime import date
from decimal import Decimal

import pytest
from portfolio import jobs
from portfolio.errors import AccountNotFound, TransactionNotFound
from portfolio.transactions.base import TransactionQuery


def test_list_transactions_returns_the_jobs_own_list(monkeypatch, client):
    monkeypatch.setattr(
        jobs,
        "get_transactions",
        lambda **kw: [
            {
                "account_id": 1,
                "broker_transaction_ref": "ref-1",
                "transaction_type": "BUY",
                "trade_datetime": "2026-01-05T00:00:00+00:00",
                "instrument_identifier": "IE00B4L5Y983",
                "instrument_identifier_kind": "ISIN",
                "quantity": "10",
                "price": "95.00",
                "native_currency": "EUR",
                "native_amount": "-950.00",
                "eur_amount": "-950.0000",
                "fx_rate": None,
                "fx_rate_source": None,
                "fees_native": None,
            }
        ],
    )

    response = client.get(
        "/transactions", params={"user_id": str(uuid.uuid4()), "account_label": "m"}
    )

    assert response.status_code == 200
    assert response.json()[0]["broker_transaction_ref"] == "ref-1"
    assert response.json()[0]["quantity"] == "10"


def test_list_transactions_requires_account_label(client):
    response = client.get("/transactions", params={"user_id": str(uuid.uuid4())})

    assert response.status_code == 422


# --- GET /transactions filters and paging (TA-3) ---


@pytest.fixture
def captured_query(monkeypatch):
    captured = {}

    def fake_get_transactions(**kw):
        captured.update(kw)
        return []

    monkeypatch.setattr(jobs, "get_transactions", fake_get_transactions)
    return captured


def _get(client, **params):
    return client.get(
        "/transactions",
        params={"user_id": str(uuid.uuid4()), "account_label": "m", **params},
    )


def test_list_transactions_without_options_asks_for_the_whole_log(client, captured_query):
    response = _get(client)

    assert response.status_code == 200
    assert captured_query["query"] == TransactionQuery()


def test_list_transactions_forwards_every_option(client, captured_query):
    response = client.get(
        "/transactions",
        params=[
            ("user_id", str(uuid.uuid4())),
            ("account_label", "m"),
            ("transaction_type", "BUY"),
            ("transaction_type", "SELL"),
            ("ticker", " VWCE.DE "),
            ("date_from", "2026-01-01"),
            ("date_to", "2026-01-31"),
            ("order", "desc"),
            ("limit", "51"),
            ("offset", "50"),
        ],
    )

    assert response.status_code == 200
    assert captured_query["query"] == TransactionQuery(
        transaction_types=("BUY", "SELL"),
        instrument_identifier="VWCE.DE",
        date_from=date(2026, 1, 1),
        date_to=date(2026, 1, 31),
        newest_first=True,
        limit=51,
        offset=50,
    )


def test_list_transactions_accepts_a_single_day_range(client, captured_query):
    response = _get(client, date_from="2026-01-05", date_to="2026-01-05")

    assert response.status_code == 200


def test_list_transactions_order_asc_is_oldest_first(client, captured_query):
    _get(client, order="asc")

    assert captured_query["query"].newest_first is False


@pytest.mark.parametrize(
    "params",
    [
        {"transaction_type": "NOT_A_TYPE"},
        {"ticker": "   "},
        {"ticker": ""},
        {"date_from": "2026-13-01"},
        {"date_to": "yesterday"},
        {"date_from": "2026-02-01", "date_to": "2026-01-31"},
        {"order": "sideways"},
        {"limit": "0"},
        {"limit": "501"},
        {"limit": "ten"},
        {"offset": "-1"},
    ],
)
def test_list_transactions_rejects_an_invalid_option(client, captured_query, params):
    response = _get(client, **params)

    assert response.status_code == 422
    assert captured_query == {}


def test_list_transactions_accepts_the_largest_page(client, captured_query):
    response = _get(client, limit="500")

    assert response.status_code == 200
    assert captured_query["query"].limit == 500


def test_create_transaction_returns_201_when_saved(monkeypatch, client):
    monkeypatch.setattr(
        jobs,
        "run_add_transaction",
        lambda **kw: {
            "status": "ok",
            "rows_saved": 1,
            "transactions_saved": 1,
            "positions_rebuild": "ok",
            "returns_rebuild": "ok",
        },
    )

    response = client.post(
        "/transactions",
        json={
            "user_id": str(uuid.uuid4()),
            "account_label": "m",
            "broker_transaction_ref": "ref-1",
            "transaction_type": "DEPOSIT",
            "trade_datetime": "2026-01-05T00:00:00+00:00",
            "native_amount": "100.00",
            "native_currency": "EUR",
        },
    )

    assert response.status_code == 201
    assert response.json() == {
        "status": "ok",
        "rows_saved": 1,
        "transactions_saved": 1,
        "positions_rebuild": "ok",
        "returns_rebuild": "ok",
    }


def test_create_transaction_returns_200_when_nothing_to_do(monkeypatch, client):
    monkeypatch.setattr(
        jobs,
        "run_add_transaction",
        lambda **kw: {
            "status": "nothing_to_do",
            "rows_saved": 0,
            "transactions_saved": 0,
            "positions_rebuild": "skipped",
            "returns_rebuild": "skipped",
        },
    )

    response = client.post(
        "/transactions",
        json={
            "user_id": str(uuid.uuid4()),
            "account_label": "m",
            "broker_transaction_ref": "ref-1",
            "transaction_type": "DEPOSIT",
            "trade_datetime": "2026-01-05T00:00:00+00:00",
            "native_amount": "100.00",
            "native_currency": "EUR",
        },
    )

    assert response.status_code == 200


def test_create_transaction_rejects_an_unknown_transaction_type(client):
    response = client.post(
        "/transactions",
        json={
            "user_id": str(uuid.uuid4()),
            "account_label": "m",
            "broker_transaction_ref": "ref-1",
            "transaction_type": "NOT_A_TYPE",
            "trade_datetime": "2026-01-05T00:00:00+00:00",
            "native_amount": "100.00",
            "native_currency": "EUR",
        },
    )

    assert response.status_code == 422


def test_create_transaction_rejects_a_naive_datetime(client):
    response = client.post(
        "/transactions",
        json={
            "user_id": str(uuid.uuid4()),
            "account_label": "m",
            "broker_transaction_ref": "ref-1",
            "transaction_type": "DEPOSIT",
            "trade_datetime": "2026-01-05T00:00:00",
            "native_amount": "100.00",
            "native_currency": "EUR",
        },
    )

    assert response.status_code == 422


def test_create_transaction_passes_fields_through(monkeypatch, client):
    captured = {}

    def fake_run_add_transaction(**kw):
        captured.update(kw)
        return {
            "status": "ok",
            "rows_saved": 1,
            "transactions_saved": 1,
            "positions_rebuild": "ok",
            "returns_rebuild": "ok",
        }

    monkeypatch.setattr(jobs, "run_add_transaction", fake_run_add_transaction)
    user_id = uuid.uuid4()

    client.post(
        "/transactions",
        json={
            "user_id": str(user_id),
            "account_label": "m",
            "broker_transaction_ref": "ref-1",
            "transaction_type": "DEPOSIT",
            "trade_datetime": "2026-01-05T00:00:00+00:00",
            "native_amount": "100.00",
            "native_currency": "EUR",
        },
    )

    assert captured["user_id"] == user_id
    assert captured["account_label"] == "m"
    assert captured["broker_transaction_ref"] == "ref-1"
    assert captured["transaction_type"] == "DEPOSIT"
    assert str(captured["native_amount"]) == "100.00"
    assert captured["native_currency"] == "EUR"


def test_import_transactions_streams_the_upload_to_a_temp_path(monkeypatch, client):
    captured = {}

    def fake_run_import_transactions(*, user_id, account_label, file_path, settings):
        captured["user_id"] = user_id
        captured["account_label"] = account_label
        captured["file_path"] = file_path
        captured["file_exists_during_call"] = file_path.exists()
        captured["file_contents"] = file_path.read_bytes()
        return {
            "status": "ok",
            "rows_saved": 3,
            "transactions_saved": 3,
            "positions_rebuild": "ok",
            "returns_rebuild": "ok",
        }

    monkeypatch.setattr(jobs, "run_import_transactions", fake_run_import_transactions)
    user_id = uuid.uuid4()

    response = client.post(
        "/transactions/import",
        data={"user_id": str(user_id), "account_label": "m"},
        files={"file": ("export.csv", b"a,b,c\n1,2,3\n", "text/csv")},
    )

    assert response.status_code == 201
    assert response.json() == {
        "status": "ok",
        "rows_saved": 3,
        "transactions_saved": 3,
        "positions_rebuild": "ok",
        "returns_rebuild": "ok",
    }
    assert captured["user_id"] == user_id
    assert captured["account_label"] == "m"
    assert captured["file_exists_during_call"] is True
    assert captured["file_contents"] == b"a,b,c\n1,2,3\n"
    # The temp file is deleted after the job returns, whether it succeeded or raised.
    assert not captured["file_path"].exists()


def test_import_transactions_deletes_the_temp_file_when_the_job_raises(monkeypatch, client):
    captured = {}

    def boom(*, user_id, account_label, file_path, settings):
        captured["file_path"] = file_path
        raise AccountNotFound("nope")

    monkeypatch.setattr(jobs, "run_import_transactions", boom)

    with pytest.raises(AccountNotFound):
        client.post(
            "/transactions/import",
            data={"user_id": str(uuid.uuid4()), "account_label": "nope"},
            files={"file": ("export.csv", b"data", "text/csv")},
        )

    assert not captured["file_path"].exists()


def test_import_cashflow_streams_the_upload_to_a_temp_path(monkeypatch, client):
    captured = {}

    def fake_run_import_cashflow(*, user_id, account_label, file_path, settings):
        captured["file_contents"] = file_path.read_bytes()
        return {
            "status": "ok",
            "rows_saved": 1,
            "transactions_saved": 1,
            "positions_rebuild": "ok",
            "returns_rebuild": "ok",
        }

    monkeypatch.setattr(jobs, "run_import_cashflow", fake_run_import_cashflow)

    response = client.post(
        "/cashflows/import",
        data={"user_id": str(uuid.uuid4()), "account_label": "m"},
        files={"file": ("account.csv", b"cash,flow\n", "text/csv")},
    )

    assert response.status_code == 201
    assert captured["file_contents"] == b"cash,flow\n"


def test_list_tickers_returns_the_jobs_list(monkeypatch, client):
    monkeypatch.setattr(jobs, "get_tickers", lambda **kw: ["AAPL", "IWDA.AS"])

    response = client.get("/instruments/tickers")

    assert response.status_code == 200
    assert response.json() == ["AAPL", "IWDA.AS"]


def test_create_transaction_accepts_a_buy_without_an_amount(monkeypatch, client):
    captured = {}

    def fake_add(**kw):
        captured.update(kw)
        return {
            "status": "ok",
            "rows_saved": 1,
            "transactions_saved": 1,
            "positions_rebuild": "ok",
            "returns_rebuild": "ok",
        }

    monkeypatch.setattr(jobs, "run_add_transaction", fake_add)

    response = client.post(
        "/transactions",
        json={
            "user_id": str(uuid.uuid4()),
            "account_label": "m",
            "broker_transaction_ref": "ref-1",
            "transaction_type": "BUY",
            "trade_datetime": "2026-01-05T00:00:00+00:00",
            "native_currency": "EUR",
            "instrument_identifier": "IWDA.AS",
            "instrument_identifier_kind": "TICKER",
            "quantity": "5",
            "price": "128.65",
        },
    )

    assert response.status_code == 201
    assert captured["native_amount"] is None


def test_create_transaction_reports_the_returns_rebuild_beside_the_positions_one(
    monkeypatch, client
):
    monkeypatch.setattr(
        jobs,
        "run_add_transaction",
        lambda **kw: {
            "status": "ok",
            "rows_saved": 1,
            "transactions_saved": 1,
            "positions_rebuild": "ok",
            "returns_rebuild": "failed",
        },
    )

    response = client.post(
        "/transactions",
        json={
            "user_id": str(uuid.uuid4()),
            "account_label": "m",
            "broker_transaction_ref": "ref-1",
            "transaction_type": "DEPOSIT",
            "trade_datetime": "2026-01-05T00:00:00+00:00",
            "native_amount": "100.00",
            "native_currency": "EUR",
        },
    )

    assert response.json()["returns_rebuild"] == "failed"


# --- DELETE /transactions ---


def _delete_params(**overrides):
    params = {"user_id": str(uuid.uuid4()), "account_label": "m", "broker_transaction_ref": "r-1"}
    params.update(overrides)
    return params


def test_delete_transaction_passes_the_triple_to_the_job_and_returns_200(monkeypatch, client):
    captured = {}

    def fake_run(**kw):
        captured.update(kw)
        return {
            "status": "ok",
            "rows_saved": 0,
            "transactions_deleted": 1,
            "positions_rebuild": "ok",
            "returns_rebuild": "skipped",
        }

    monkeypatch.setattr(jobs, "run_delete_transaction", fake_run)
    params = _delete_params(broker_transaction_ref="manual-1 / with spaces")

    response = client.delete("/transactions", params=params)

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "transactions_deleted": 1,
        "positions_rebuild": "ok",
        "returns_rebuild": "skipped",
    }
    assert str(captured["user_id"]) == params["user_id"]
    assert captured["account_label"] == "m"
    assert captured["broker_transaction_ref"] == "manual-1 / with spaces"


@pytest.mark.parametrize("missing", ["user_id", "account_label", "broker_transaction_ref"])
def test_delete_transaction_requires_every_part_of_the_key(client, missing):
    params = _delete_params()
    del params[missing]

    assert client.delete("/transactions", params=params).status_code == 422


def test_delete_transaction_lets_a_missing_transaction_reach_the_404_handler(monkeypatch, client):
    """app.py maps TransactionNotFound to its status_code (404); this bare test app has no
    handlers, so the route's part is only to let it through."""

    def boom(**kw):
        raise TransactionNotFound("no such transaction")

    monkeypatch.setattr(jobs, "run_delete_transaction", boom)

    with pytest.raises(TransactionNotFound):
        client.delete("/transactions", params=_delete_params())
    assert TransactionNotFound.status_code == 404


# --- PUT /transactions ---


def _update_body(**overrides):
    body = {
        "user_id": str(uuid.uuid4()),
        "account_label": "m",
        "broker_transaction_ref": "manual-1",
        "transaction_type": "BUY",
        "trade_datetime": "2026-03-01T10:00:00+00:00",
        "native_currency": "EUR",
        "instrument_identifier": "IWDA.AS",
        "instrument_identifier_kind": "TICKER",
        "quantity": "12",
        "price": "50",
    }
    body.update(overrides)
    return body


def _update_result(updated=1):
    return {
        "status": "ok" if updated else "nothing_to_do",
        "rows_saved": updated,
        "transactions_updated": updated,
        "positions_rebuild": "ok" if updated else "skipped",
        "returns_rebuild": "skipped",
    }


def test_update_transaction_passes_the_fields_to_the_job_and_returns_200(monkeypatch, client):
    captured = {}

    def fake_run(**kw):
        captured.update(kw)
        return _update_result()

    monkeypatch.setattr(jobs, "run_update_transaction", fake_run)
    body = _update_body()

    response = client.put("/transactions", json=body)

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "transactions_updated": 1,
        "positions_rebuild": "ok",
        "returns_rebuild": "skipped",
    }
    assert str(captured["user_id"]) == body["user_id"]
    assert captured["broker_transaction_ref"] == "manual-1"
    assert captured["quantity"] == Decimal("12")
    assert captured["native_amount"] is None
    assert captured["instrument_identifier_kind"] == "TICKER"


def test_update_transaction_returns_200_when_nothing_changed(monkeypatch, client):
    monkeypatch.setattr(jobs, "run_update_transaction", lambda **kw: _update_result(0))

    response = client.put("/transactions", json=_update_body())

    assert response.status_code == 200
    assert response.json()["status"] == "nothing_to_do"


def test_update_transaction_rejects_a_naive_datetime(client):
    response = client.put("/transactions", json=_update_body(trade_datetime="2026-03-01T10:00:00"))

    assert response.status_code == 422


def test_update_transaction_rejects_an_unknown_transaction_type(client):
    response = client.put("/transactions", json=_update_body(transaction_type="GIFT"))

    assert response.status_code == 422


def test_update_transaction_lets_a_missing_transaction_reach_the_404_handler(monkeypatch, client):
    def boom(**kw):
        raise TransactionNotFound("no such transaction")

    monkeypatch.setattr(jobs, "run_update_transaction", boom)

    with pytest.raises(TransactionNotFound):
        client.put("/transactions", json=_update_body())


def test_currency_route_passes_through_data_store_list(monkeypatch, client):
    class CurrencySource:
        def list_currencies(self):
            return ["JPY", "CAD"]

    monkeypatch.setattr(jobs, "_require_datastore_client", lambda *args, **kwargs: CurrencySource())

    response = client.get("/instruments/currencies")

    assert response.status_code == 200
    assert response.json() == ["JPY", "CAD"]
