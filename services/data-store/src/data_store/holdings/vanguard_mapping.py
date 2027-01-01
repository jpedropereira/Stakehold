"""Vanguard's holdings lines -> `etf_holdings`' columns (`column_mapping.COLUMN_MAPPING`).

Vanguard gives each line a listing country (`bloombergIsoCountry`) but no exchange or currency,
which iShares gives and which pricing and the look-through rely on. They are derived here, at
ingest, from `MARKETS`. The country is the market of listing, not the issuer's home: Tencent
(a Cayman ISIN) is under HK and Linde (an Irish ISIN) under US. So it names the venue.

**How MARKETS was checked** (VWCE's 2026-11-30 snapshot, 2026-12-22). Each line's yfinance close
for the report date was divided by Vanguard's own USD price (market value / shares). Within a
market that ratio is the FX rate, so a wrong symbol stands out. A market gets an exchange only
where its lines' symbols resolved to the right listings:
- All of HK (329/329) and CH (50/50) matched, and the top eight lines of each other mapped
  market, apart from the single gaps below.
- KR maps to KOSPI: 141/144 matched; KOSDAQ listings (e.g. 196170) don't resolve.
- TW maps to TWSE: 124/137 matched; TPEx listings (e.g. 6223) don't resolve.
- FI, KW and HU each had one line with no data (e.g. NDA, Nordea); kept.
- No exchange (country and currency only), because Vanguard's Bloomberg symbols aren't
  yfinance's: IN (HDFCB, not HDFCBANK), SE and DK (INVEB, not INVE-B), SG (DBS, not D05),
  SA (RJHI, not 1120), AE, CL, CO and IE (several of the top lines without data), MY, PH, RO,
  IS and VN (no suffix in the config).
Those lines are coverage gaps: look-through still counts them by country, sector and currency,
but they aren't priced and a stock held directly can't be matched to them.

**Trade-off.** Unlike iShares' exchange, which is stored as scraped and resolved at fetch time,
this one is derived at ingest. Correcting MARKETS reaches only snapshots ingested after the
change, not stored ones.
"""

import logging
from collections import Counter
from dataclasses import dataclass

import pandas as pd
from data_store.holdings.column_mapping import COLUMN_MAPPING

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Market:
    location: str  # iShares' spelling, so one country is one look-through bucket
    currency: str  # the listing currency
    exchange: str | None  # a key of yfinance_exchange_suffixes.yaml, or None (see above)


# Locations are iShares' spellings as stored for IWDA (developed markets). The emerging-market
# ones couldn't be checked against a stored iShares snapshot.
MARKETS = {
    "US": Market("United States", "USD", "US Composite"),
    "JP": Market("Japan", "JPY", "Tokyo Stock Exchange"),
    "GB": Market("United Kingdom", "GBP", "London Stock Exchange"),
    "TW": Market("Taiwan", "TWD", "Taiwan Stock Exchange"),
    "CA": Market("Canada", "CAD", "Toronto Stock Exchange"),
    "HK": Market("Hong Kong", "HKD", "Hong Kong Exchanges And Clearing Ltd"),
    "CH": Market("Switzerland", "CHF", "SIX Swiss Exchange"),
    "KR": Market("Korea", "KRW", "Korea Exchange (Stock Market)"),
    "FR": Market("France", "EUR", "Nyse Euronext - Euronext Paris"),
    "DE": Market("Germany", "EUR", "Xetra"),
    "AU": Market("Australia", "AUD", "Asx - All Markets"),
    "NL": Market("Netherlands", "EUR", "Euronext Amsterdam"),
    "ES": Market("Spain", "EUR", "Bolsa De Madrid"),
    "IT": Market("Italy", "EUR", "Borsa Italiana"),
    "BR": Market("Brazil", "BRL", "XBSP"),
    "ZA": Market("South Africa", "ZAR", "Johannesburg Stock Exchange"),
    "IL": Market("Israel", "ILS", "Tel Aviv Stock Exchange"),
    "BE": Market("Belgium", "EUR", "Nyse Euronext - Euronext Brussels"),
    "MX": Market("Mexico", "MXN", "Bolsa Mexicana De Valores"),
    "FI": Market("Finland", "EUR", "Nasdaq Omx Helsinki Ltd."),
    "TH": Market("Thailand", "THB", "Stock Exchange Of Thailand"),
    "NO": Market("Norway", "NOK", "Oslo Bors Asa"),
    "PL": Market("Poland", "PLN", "Warsaw Stock Exchange/Equities/Main Market"),
    "AT": Market("Austria", "EUR", "Wiener Boerse Ag"),
    "QA": Market("Qatar", "QAR", "Qatar Exchange"),
    "TR": Market("Turkey", "TRY", "Istanbul Stock Exchange"),
    "KW": Market("Kuwait", "KWD", "Kuwait Stock Exchange"),
    "GR": Market("Greece", "EUR", "Athens Exchange S.A. Cash Market"),
    "ID": Market("Indonesia", "IDR", "Indonesia Stock Exchange"),
    "NZ": Market("New Zealand", "NZD", "New Zealand Exchange Ltd"),
    "PT": Market("Portugal", "EUR", "Nyse Euronext - Euronext Lisbon"),
    "HU": Market("Hungary", "HUF", "Budapest Stock Exchange"),
    "CZ": Market("Czech Republic", "CZK", "Prague Stock Exchange"),
    "EG": Market("Egypt", "EGP", "Egyptian Exchange"),
    # China A shares: the exchange comes from the code (_china_a_share_exchange).
    "CN": Market("China", "CNY", None),
    # Country and currency only: see the module docstring.
    "IN": Market("India", "INR", None),
    "SE": Market("Sweden", "SEK", None),
    "DK": Market("Denmark", "DKK", None),
    "SG": Market("Singapore", "SGD", None),
    "SA": Market("Saudi Arabia", "SAR", None),
    "AE": Market("United Arab Emirates", "AED", None),
    "CL": Market("Chile", "CLP", None),
    "CO": Market("Colombia", "COP", None),
    "IE": Market("Ireland", "EUR", None),
    "MY": Market("Malaysia", "MYR", None),
    "PH": Market("Philippines", "PHP", None),
    "RO": Market("Romania", "RON", None),
    "IS": Market("Iceland", "ISK", None),
    "VN": Market("Vietnam", "VND", None),
}

# Vanguard's security types. Only a line that trades as the share is "Equity", the class that
# pricing and the read API treat as a single name; a right or warrant isn't priced.
_ASSET_CLASSES = {
    "EQ.STOCK": "Equity",
    "EQ.REIT": "Equity",
    "EQ.PREF": "Equity",
    "EQ.DRCPT": "Equity",  # depositary receipts (PDD)
    "EQ.FSH": "Equity",  # Thai foreign-board shares
    "EQ.RIGHT": "Rights",
    "EQ.WRT": "Warrants",
    "CRNY": "Cash",
    "CT.FOREX": "FX",
    "CT.SPOT": "FX",
    "DE.IND": "Futures",
    "CT.PORTSWAP": "Swaps",  # VWCE's China A-share exposure via a total-return swap
}
_EQUITY = "Equity"
# iShares' sector for its cash and derivative lines.
_NON_EQUITY_SECTOR = "Cash and/or Derivatives"
# GICS sector names where iShares' labels differ.
_SECTORS = {"Communication Services": "Communication"}
# The lines whose ticker is a currency code: a cash balance or one leg of an FX trade.
_CURRENCY_LINES = {"CRNY", "CT.FOREX", "CT.SPOT"}


def normalize_vanguard_holdings(fund_key: str, items: list[dict]) -> pd.DataFrame:
    """One row per line, every line kept so the snapshot's weights still sum to the whole fund.
    An unknown security type or country is warned about and stored with the derived columns
    NULL, never dropped."""
    rows = [_row(item) for item in items]
    df = pd.DataFrame(rows, columns=list(COLUMN_MAPPING))
    for column, spec in COLUMN_MAPPING.items():
        if spec["dtype"] == "float":
            df[column] = pd.to_numeric(df[column], errors="coerce")
        else:
            # NA-preserving under pandas >= 3.0, as in repository.normalize_holdings.
            df[column] = df[column].astype(str)
    _warn_unknown(fund_key, items)
    _log_summary(fund_key, items, df)
    return df


def _row(item: dict) -> dict:
    security_type = item.get("securityType")
    asset_class = _ASSET_CLASSES.get(security_type)
    country = item.get("bloombergIsoCountry")
    market = MARKETS.get(country)
    ticker = item.get("ticker") or None
    is_equity = asset_class == _EQUITY
    if is_equity:
        sector = item.get("gicsSectorDescription")
        sector = _SECTORS.get(sector, sector)
    else:
        sector = _NON_EQUITY_SECTOR if asset_class else None
    return {
        "holding_ticker": ticker,
        "holding_name": item.get("securityLongDescription") or item.get("issuerName"),
        "sector": sector,
        "asset_class": asset_class,
        "market_value": item.get("marketValueBaseCurrency"),
        "weight_percent": item.get("marketValuePercentage"),
        "notional_value": None,
        "shares": item.get("quantity"),
        "price": None,
        "location": market.location if market else None,
        "exchange": _exchange(country, ticker, market) if is_equity else None,
        "currency": _currency(security_type, ticker, market),
    }


def _exchange(country: str | None, ticker: str | None, market: Market | None) -> str | None:
    if country == "CN":
        return _china_a_share_exchange(ticker)
    return market.exchange if market else None


def _china_a_share_exchange(ticker: str | None) -> str | None:
    # Shanghai codes start with 6 (688 is its STAR board), Shenzhen's with 0 or 3. Any other
    # code (a B share's 9 or 2) gets no exchange rather than a guess.
    if not ticker or not ticker.isdigit() or len(ticker) != 6:
        return None
    if ticker.startswith("6"):
        return "Shanghai Stock Exchange"
    if ticker.startswith(("0", "3")):
        return "Shenzhen Stock Exchange"
    return None


def _currency(security_type: str | None, ticker: str | None, market: Market | None) -> str | None:
    if security_type in _CURRENCY_LINES and ticker and len(ticker) == 3 and ticker.isalpha():
        return ticker
    return market.currency if market else None


def _warn_unknown(fund_key: str, items: list[dict]) -> None:
    types = Counter(
        i.get("securityType") for i in items if i.get("securityType") not in _ASSET_CLASSES
    )
    for security_type, n in sorted(types.items(), key=lambda kv: str(kv[0])):
        logger.warning(
            "vanguard: %s: %d line(s) of unknown security type %r stored without an asset class.",
            fund_key,
            n,
            security_type,
        )
    # Only an equity line needs its country: a cash or FX line's currency is its own ticker
    # (VWCE's euro cash is under Bloomberg's "XE", the eurozone).
    countries = Counter(
        i.get("bloombergIsoCountry")
        for i in items
        if _ASSET_CLASSES.get(i.get("securityType")) == _EQUITY
        and i.get("bloombergIsoCountry") is not None
        and i.get("bloombergIsoCountry") not in MARKETS
    )
    for country, n in sorted(countries.items()):
        logger.warning(
            "vanguard: %s: %d equity line(s) listed in unknown country %r stored without a "
            "location, exchange or currency.",
            fund_key,
            n,
            country,
        )


def _log_summary(fund_key: str, items: list[dict], df: pd.DataFrame) -> None:
    equity = df["asset_class"] == _EQUITY
    without = Counter(
        str(item.get("bloombergIsoCountry"))
        for item, is_equity, exchange in zip(items, equity, df["exchange"])
        if is_equity and pd.isna(exchange)
    )
    n_without = sum(without.values())
    detail = ", ".join(
        f"{c}: {n}" for c, n in sorted(without.items(), key=lambda kv: (-kv[1], kv[0]))
    )
    logger.info(
        "vanguard: %s: %d line(s), %d equity line(s): %d with a listing exchange, %d without%s.",
        fund_key,
        len(df),
        int(equity.sum()),
        int(equity.sum()) - n_without,
        n_without,
        f" ({detail})" if n_without else "",
    )
