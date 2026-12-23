"""iShares as a holdings provider: resolve the fund page's CSV export URL in a browser
(`scraper.py`), fetch and parse the CSV (`parser.py`), and map its columns
(`repository.normalize_holdings`)."""

import logging
from datetime import date, datetime

from data_store.config_loader import FundConfig
from data_store.holdings.base import HoldingsSnapshot
from data_store.holdings.parser import fetch_holdings_csv
from data_store.holdings.repository import normalize_holdings
from data_store.holdings.scraper import get_holdings_csv_url

logger = logging.getLogger(__name__)

# The CSV preamble's "Fund Holdings as of" value, e.g. "13/Aug/2026".
_REPORT_DATE_FORMAT = "%d/%b/%Y"


class ISharesHoldingsSource:
    def latest_report_date(self, fund: FundConfig) -> date | None:
        # The report date is only on the fund page, and loading that page in a browser is most
        # of what a fetch costs. So iShares never claims one and each run fetches.
        return None

    def fetch(self, fund: FundConfig) -> HoldingsSnapshot:
        raw = fetch_holdings_csv(get_holdings_csv_url(fund.url))
        return HoldingsSnapshot(
            holdings=normalize_holdings(raw),
            report_date=_parse_report_date(fund.key, raw.attrs.get("report_date")),
        )


def _parse_report_date(fund_key: str, text: str | None) -> date | None:
    if text is None:
        return None
    try:
        return datetime.strptime(text, _REPORT_DATE_FORMAT).date()
    except ValueError:
        logger.warning(
            "ingest-holdings: %s: unreadable report date %r in the iShares CSV; storing none.",
            fund_key,
            text,
        )
        return None
