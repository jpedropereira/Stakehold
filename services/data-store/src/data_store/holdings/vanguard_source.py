"""Vanguard as a holdings provider: the GraphQL API behind a Vanguard UK fund page's holdings
table (`POST https://www.vanguard.co.uk/gpx/graphql`, as the page itself calls it).

Why the API rather than the page's spreadsheet download: the download is generated in the
browser from the same query, and the query is a plain HTTP request (no browser, no session),
which a browser-driven download is not. The page's own query filters to securities; this one
doesn't, so cash, FX forwards, futures and swaps come too and the lines sum to the whole fund.

Vanguard's terms of use license the site for personal, informational, non-commercial use and
prohibit "repeated automated access" that could overburden it (see the README). So this asks
little: one one-line request to read the report date (`latest_report_date`), which lets the
pipeline skip the fund when that report is stored, and otherwise a few pages, spaced out.
"""

import logging
import time
from collections.abc import Callable
from datetime import date
from urllib.parse import urlsplit

import requests
from data_store.config_loader import FundConfig
from data_store.holdings.base import HoldingsSnapshot
from data_store.holdings.vanguard_mapping import normalize_vanguard_holdings
from data_store.provider_retry import with_retries

logger = logging.getLogger(__name__)

GRAPHQL_URL = "https://www.vanguard.co.uk/gpx/graphql"
# The API refuses a request without a consumer id; these are the ones the UK site sends.
_HEADERS = {
    "content-type": "application/json",
    "x-consumer-id": "uk2",
    "apollographql-client-name": "gpx",
}
# The page's own page size. VWCE (3,929 lines) is three pages.
PAGE_SIZE = 1500
# The pause before each page after the first.
PAGE_DELAY_SECONDS = 2.0
MAX_RETRIES = 3
BACKOFF_BASE_SECONDS = 5.0
# (connect, read): finite, because this runs as an Airflow task (see parser._REQUEST_TIMEOUT).
_REQUEST_TIMEOUT = (10, 120)
_PRODUCT_HOST = "www.vanguard.co.uk"

_QUERY = """
query HoldingsQuery($portIds: [String!], $limit: Float, $lastItemKey: String) {
  borHoldings(portIds: $portIds) {
    holdings(limit: $limit, lastItemKey: $lastItemKey) {
      items {
        issuerName securityLongDescription gicsSectorDescription marketValuePercentage
        marketValueBaseCurrency quantity ticker securityType bloombergIsoCountry effectiveDate
      }
      totalHoldings
      lastItemKey
    }
  }
}
"""


class VanguardError(Exception):
    """Raised when a Vanguard fund's holdings can't be had or don't add up."""


def _post_graphql(payload: dict) -> dict:
    """The response body. Vanguard answers a query its schema rejects with HTTP 500 and a
    GraphQL `errors` body, so such a body is returned for the caller to raise as an answer;
    only an error status without one is an HTTP error (which `provider_retry` retries)."""
    response = requests.post(GRAPHQL_URL, json=payload, headers=_HEADERS, timeout=_REQUEST_TIMEOUT)
    if response.status_code >= 400:
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and body.get("errors"):
            return body
    response.raise_for_status()
    return response.json()


class VanguardHoldingsSource:
    def __init__(
        self,
        post: Callable[[dict], dict] = _post_graphql,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._post = post
        self._sleep = sleep

    def latest_report_date(self, fund: FundConfig) -> date | None:
        holdings = self._page(fund, _port_id(fund), limit=1, last_item_key=None)
        items = holdings["items"]
        return date.fromisoformat(items[0]["effectiveDate"]) if items else None

    def fetch(self, fund: FundConfig) -> HoldingsSnapshot:
        port_id = _port_id(fund)
        items: list[dict] = []
        last_item_key = None
        total = None
        while True:
            if items:
                self._sleep(PAGE_DELAY_SECONDS)
            holdings = self._page(fund, port_id, limit=PAGE_SIZE, last_item_key=last_item_key)
            items.extend(holdings["items"])
            total = holdings["totalHoldings"]
            last_item_key = holdings["lastItemKey"]
            logger.info("vanguard: %s: %d of %s line(s) fetched.", fund.key, len(items), total)
            if not last_item_key:
                break

        if not items:
            raise VanguardError(f"{fund.key}: Vanguard returned no holdings for {port_id}.")
        if len(items) != total:
            raise VanguardError(
                f"{fund.key}: Vanguard returned {len(items)} of {total} line(s); "
                "refusing a partial snapshot."
            )
        report_dates = {item.get("effectiveDate") for item in items}
        if len(report_dates) != 1:
            raise VanguardError(
                f"{fund.key}: the snapshot mixes report dates {sorted(map(str, report_dates))}."
            )
        return HoldingsSnapshot(
            holdings=normalize_vanguard_holdings(fund.key, items),
            report_date=date.fromisoformat(report_dates.pop()),
        )

    def _page(self, fund: FundConfig, port_id: str, *, limit: int, last_item_key) -> dict:
        payload = {
            "query": _QUERY,
            "variables": {"portIds": [port_id], "limit": limit, "lastItemKey": last_item_key},
        }
        body = with_retries(
            lambda: self._post(payload),
            description=f"{fund.key} holdings",
            log_prefix="vanguard",
            max_retries=MAX_RETRIES,
            backoff_base_seconds=BACKOFF_BASE_SECONDS,
        )
        if body is None:
            raise VanguardError(f"{fund.key}: could not reach Vanguard's holdings API.")
        if body.get("errors"):
            messages = "; ".join(str(e.get("message")) for e in body["errors"])
            raise VanguardError(f"{fund.key}: Vanguard's holdings API answered: {messages}")
        funds = (body.get("data") or {}).get("borHoldings") or []
        if not funds or not funds[0].get("holdings"):
            raise VanguardError(f"{fund.key}: Vanguard has no holdings for port id {port_id}.")
        return funds[0]["holdings"]


def _port_id(fund: FundConfig) -> str:
    """The fund's Vanguard port id, the numeric segment of its UK product page URL
    (".../product/etf/equity/9679/ftse-all-world-ucits-etf-usd-accumulating")."""
    url = urlsplit(fund.url)
    segments = [s for s in url.path.split("/") if s]
    numeric = [s for s in segments if s.isdigit()]
    if (
        url.scheme != "https"
        or url.netloc != _PRODUCT_HOST
        or "product" not in segments
        or len(numeric) != 1
    ):
        raise VanguardError(
            f"{fund.key}: {fund.url!r} is not a Vanguard UK product page "
            f"(https://{_PRODUCT_HOST}/.../product/<type>/<class>/<port id>/<name>)."
        )
    return numeric[0]
