# Holdings providers

How `pipeline.ingest_holdings` gets a fund's snapshot from its provider, and what each provider
needs. Split out of [`architecture.md`](architecture.md) for size; the source Protocol and the
registry are described there, under "The three-file shape of a domain module" and "Extension
points". The stored columns are in [`schema.md`](schema.md#etf_holdings).

## Every provider

**A fund whose provider has nothing newer is skipped.** Each snapshot stores the provider's own
report date (`etf_holdings.report_date`) beside its scrape date. Before fetching, the pipeline
asks the source for its current report date, through the cheap check
`HoldingsSource.latest_report_date`. If that date is already the newest stored snapshot's, the
fund is skipped. A provider that can only tell by fetching answers None and is always fetched.
iShares is one: its report date is on the fund page, and loading that page is most of a fetch's
cost. The skip exists for Vanguard, which publishes monthly (see below).

**Every provider's snapshot is validated before it replaces the stored one**
(`repository.validate_snapshot`): every stored column present, and weights finite with a
positive total. A broken export then fails its fund without deleting the fund's last good
snapshot.

## iShares

The scraper first reads the server-rendered holdings component context and report
date to construct the same BlackRock document URL as the provider's download button. Where the
component context is unavailable it captures the browser's download request as before. The CSV
parser preserves ticker strings (including leading zeroes), and malformed weights are rejected
before replacement. This preserves the existing snapshot identity and allows pricing and
exposure reads to apply updated ticker mappings to stored source rows.

## Vanguard

Vanguard UK's fund pages fill their holdings table from a GraphQL API
(`POST https://www.vanguard.co.uk/gpx/graphql`, `borHoldings`). `vanguard_source.py` makes the
same query as plain HTTP requests (no browser, no session), paging 1,500 lines at a time with a
`lastItemKey` cursor. A fund's port id comes from its product page URL. The page's spreadsheet
download is generated in the browser from the same data, so it isn't used. The page's own query
filters to securities. This one doesn't, so cash, FX forwards, futures and a total-return swap
come too, and VWCE's lines sum to 100%.

**Asking little of the site.** Vanguard's terms license the site for personal, non-commercial use
and prohibit "repeated automated access" that could overburden it ([`README.md`](../README.md#provider-terms)).
So the source's report-date check is a single one-line request, and the weekly run skips the fund
until a new month-end snapshot appears: roughly three page requests a month. Pages are spaced 2
seconds apart, retried through `provider_retry.py`. A snapshot with lines missing or mixed report
dates is refused.

**Vanguard answers a query its schema rejects with HTTP 500 and a GraphQL `errors` body** (for
example `limit` sent as an `Int`; the schema types it `Float`). The transport returns that body,
so it fails the fund at once with Vanguard's message, rather than being retried as an outage.

**Exchange and currency are derived at ingest.** Vanguard gives each line a listing country but
no exchange or currency, and pricing and look-through need both. `vanguard_mapping.MARKETS`
maps each country to iShares' spelling of its name (one country stays one look-through bucket),
its currency and a listing exchange from `yfinance_exchange_suffixes.yaml`. That makes the rest
of the service, ticker resolution included, provider-agnostic. Vanguard's symbols are Bloomberg
style, so a few normalisers gained a "/" rule ("BRK/B", "RR/", "TECK/B", "DELTA/F"). iShares never
writes a "/", so its symbols are untouched. US lines get "US Composite", not an exchange, since
Vanguard doesn't say which one. The map was checked against prices: a line's yfinance close
divided by Vanguard's own USD price is the FX rate, the same for every line of a market, so a
wrong symbol stands out. The details are in the module's docstring.

Known limits, each a coverage gap rather than an error:

- **Markets without a listing.** India, Sweden, Denmark, Singapore, Saudi Arabia and a few others
  have no exchange, because Vanguard's Bloomberg symbols aren't yfinance's (HDFCB for HDFCBANK,
  INVEB for INVE-B). Their lines still count by country, sector and currency, but aren't priced,
  and a stock held directly can't match them. That is 4.30% of VWCE's 2026-11-30 snapshot.
  `ingest-market-data` warns about them once per fund ("N holding(s) have no listing
  exchange"), not once per line, which would be hundreds; a named exchange missing from the
  mapping still gets a warning of its own. KOSDAQ and TPEx lines resolve with KOSPI's and
  TWSE's suffixes, and so return no data.
- **Location means the listing market.** Vanguard's country is where a line is listed: Tencent
  is under Hong Kong, where iShares says China. The same company can therefore sit in two
  countries across the two providers.
- **Derived, not raw.** iShares' exchange is stored as scraped and resolved at read and fetch
  time, so a mapping fix applies to stored snapshots. A fix to `MARKETS` reaches only snapshots
  ingested after it. The next monthly snapshot replaces the old one anyway.
- **A weekly schedule for monthly data.** Vanguard publishes each month-end snapshot about three
  weeks later, so a stored VWCE snapshot can describe holdings up to about seven weeks old. The
  read API's `report_date` says which date a snapshot describes.
