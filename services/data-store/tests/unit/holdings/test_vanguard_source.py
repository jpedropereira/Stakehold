"""The Vanguard holdings source: the paged GraphQL query behind a Vanguard UK fund page. The
transport is faked: every page here is synthetic, in the shape the API returned for VWCE on
2026-12-22."""

import logging
from datetime import date

import pytest
from data_store.config_loader import FundConfig
from data_store.holdings import vanguard_source
from data_store.holdings.vanguard_source import VanguardError, VanguardHoldingsSource

URL = (
    "https://www.vanguard.co.uk/professional/product/etf/equity/9679/"
    "ftse-all-world-ucits-etf-usd-accumulating"
)


def make_fund(url=URL):
    return FundConfig(
        key="vwce",
        display_name="Vanguard FTSE All-World",
        provider="vanguard",
        url=url,
        isin=None,
        price_source="yfinance",
        enabled=True,
    )


def item(ticker, weight, *, country="US", security_type="EQ.STOCK", effective="2026-11-30"):
    return {
        "issuerName": f"{ticker} Inc",
        "securityLongDescription": f"{ticker} Inc",
        "gicsSectorDescription": "Information Technology",
        "marketValuePercentage": weight,
        "marketValueBaseCurrency": weight * 1000,
        "quantity": 10,
        "ticker": ticker,
        "securityType": security_type,
        "bloombergIsoCountry": country,
        "effectiveDate": effective,
    }


def page(items, *, total, last_item_key=None):
    return {
        "data": {
            "borHoldings": [
                {"holdings": {"items": items, "totalHoldings": total, "lastItemKey": last_item_key}}
            ]
        }
    }


class FakePost:
    """Answers each request with the next scripted response (a dict, or an exception to raise),
    and records the GraphQL variables of each request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.variables = []

    def __call__(self, payload):
        self.variables.append(payload["variables"])
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_source(post):
    sleeps = []
    return VanguardHoldingsSource(post=post, sleep=sleeps.append), sleeps


def test_fetch_follows_every_page_and_returns_each_line_once():
    post = FakePost(
        page([item("AAPL", 60.0)], total=3, last_item_key="k1"),
        page([item("MSFT", 30.0)], total=3, last_item_key="k2"),
        page([item("USD", 10.0, security_type="CRNY")], total=3),
    )
    source, sleeps = make_source(post)

    snapshot = source.fetch(make_fund())

    assert snapshot.holdings["holding_ticker"].tolist() == ["AAPL", "MSFT", "USD"]
    assert snapshot.report_date == date(2026, 11, 30)
    assert [v["lastItemKey"] for v in post.variables] == [None, "k1", "k2"]
    assert {tuple(v["portIds"]) for v in post.variables} == {("9679",)}
    # Pages are spaced out: one pause before each page after the first.
    assert sleeps == [vanguard_source.PAGE_DELAY_SECONDS] * 2


def test_fetch_asks_for_every_security_type():
    # The page's own query filters to securities, dropping cash, FX forwards, futures and swaps
    # (0.87% of VWCE); without a filter the lines sum to the whole fund.
    post = FakePost(page([item("AAPL", 100.0)], total=1))
    source, _ = make_source(post)

    source.fetch(make_fund())

    assert "securityTypes" not in post.variables[0]


def test_fetch_rejects_a_snapshot_with_lines_missing():
    post = FakePost(page([item("AAPL", 60.0)], total=2))
    source, _ = make_source(post)

    with pytest.raises(VanguardError, match="1 of 2"):
        source.fetch(make_fund())


def test_fetch_rejects_a_snapshot_mixing_report_dates():
    post = FakePost(page([item("AAPL", 60.0), item("MSFT", 40.0, effective="2026-10-31")], total=2))
    source, _ = make_source(post)

    with pytest.raises(VanguardError, match="report dates"):
        source.fetch(make_fund())


def test_fetch_rejects_an_empty_snapshot():
    post = FakePost(page([], total=0))
    source, _ = make_source(post)

    with pytest.raises(VanguardError, match="no holdings"):
        source.fetch(make_fund())


def test_fetch_rejects_an_unknown_fund():
    post = FakePost({"data": {"borHoldings": []}})
    source, _ = make_source(post)

    with pytest.raises(VanguardError, match="9679"):
        source.fetch(make_fund())


def test_a_graphql_error_is_raised_with_its_message():
    post = FakePost({"errors": [{"message": "x-consumer-id must be provided"}]})
    source, _ = make_source(post)

    with pytest.raises(VanguardError, match="x-consumer-id must be provided"):
        source.fetch(make_fund())


def test_a_transient_failure_is_retried(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(vanguard_source, "BACKOFF_BASE_SECONDS", 0)
    post = FakePost(TimeoutError("read timed out"), page([item("AAPL", 100.0)], total=1))
    source, _ = make_source(post)

    snapshot = source.fetch(make_fund())

    assert snapshot.holdings["holding_ticker"].tolist() == ["AAPL"]
    assert "transient error" in caplog.text


def test_a_page_that_never_arrives_fails_the_fetch(monkeypatch):
    monkeypatch.setattr(vanguard_source, "MAX_RETRIES", 2)
    monkeypatch.setattr(vanguard_source, "BACKOFF_BASE_SECONDS", 0)
    post = FakePost(TimeoutError("read timed out"), TimeoutError("read timed out"))
    source, _ = make_source(post)

    with pytest.raises(VanguardError, match="could not reach"):
        source.fetch(make_fund())


def test_latest_report_date_asks_for_one_line_only():
    post = FakePost(page([item("AAPL", 5.0)], total=3929, last_item_key="k1"))
    source, _ = make_source(post)

    assert source.latest_report_date(make_fund()) == date(2026, 11, 30)
    assert len(post.variables) == 1
    assert post.variables[0]["limit"] == 1


def test_latest_report_date_is_none_for_an_empty_snapshot():
    source, _ = make_source(FakePost(page([], total=0)))

    assert source.latest_report_date(make_fund()) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://www.vanguard.co.uk/professional/product/etf/equity/ftse-all-world",  # no port id
        "https://www.example.com/professional/product/etf/equity/9679/x",  # not Vanguard UK
        "http://www.vanguard.co.uk/professional/product/etf/equity/9679/x",  # not https
    ],
)
def test_a_fund_url_that_is_not_a_vanguard_uk_product_page_is_refused(url):
    source, _ = make_source(FakePost())

    with pytest.raises(VanguardError, match="product page"):
        source.fetch(make_fund(url))


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"{self.status_code} Server Error")


def test_a_graphql_error_sent_with_a_500_is_answered_not_retried(monkeypatch):
    # Vanguard answers a query its schema rejects with HTTP 500 and an `errors` body. That is
    # a permanent answer, so it must reach the caller as one, not be retried as an outage.
    errors = {
        "errors": [
            {"message": 'Variable "$limit" of type "Int" used in position expecting type "Float".'}
        ]
    }
    monkeypatch.setattr(
        vanguard_source.requests, "post", lambda *a, **kw: FakeResponse(500, errors)
    )

    assert vanguard_source._post_graphql({"query": "{}"}) == errors


def test_a_500_without_a_graphql_body_is_an_http_error(monkeypatch):
    import requests

    monkeypatch.setattr(vanguard_source.requests, "post", lambda *a, **kw: FakeResponse(500, None))

    with pytest.raises(requests.HTTPError):
        vanguard_source._post_graphql({"query": "{}"})


def test_the_query_declares_limit_as_vanguards_float():
    # Vanguard's schema types `limit` as Float; an Int variable is refused (checked 2026-12-22).
    assert "$limit: Float" in vanguard_source._QUERY
