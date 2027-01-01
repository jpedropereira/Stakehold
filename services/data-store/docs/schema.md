# data-store schema

DDL lives at `src/data_store/db/schema.sql` and is applied via `data-store db init`. This document
explains the *why* behind each table's grain and loading strategy; keep it in lockstep with any
schema change (see `.claude/rules/data-schema.md`). For how the service around these tables is
structured, see [`architecture.md`](architecture.md). The approved knowledge graph tables (`kg_*`) and
the Neo4j model are in [`graph-schema.md`](graph-schema.md) until the tables exist.

## `etf_holdings`

One row per `(fund_key, as_of_date, holding)` — a full snapshot of an ETF's constituents as fetched
from its provider (iShares or Vanguard, by the fund's `provider:`) on a given date. Every line is
kept, cash and derivatives included, so a snapshot's weights sum to the whole fund.

| Column           | Type            | Notes                                                       |
|------------------|-----------------|---------------------------------------------------------------|
| `id`             | `BIGSERIAL`     | Surrogate PK.                                                  |
| `fund_key`       | `VARCHAR(50)`   | Matches the `key` in `config/etfs.yaml`.                       |
| `as_of_date`     | `DATE`          | The scrape date: when the snapshot was fetched. Part of the snapshot's identity: a rerun the same day replaces it. |
| `holding_ticker` | `VARCHAR(20)`   | Nullable — cash/derivative lines have none.                    |
| `holding_name`   | `VARCHAR(200)`  |                                                                 |
| `sector`         | `VARCHAR(100)`  |                                                                 |
| `asset_class`    | `VARCHAR(100)`  |                                                                 |
| `market_value`   | `NUMERIC(20,2)` |                                                                 |
| `weight_percent` | `NUMERIC(9,4)`  | Wider than the data needs (weights are <100) on purpose: a snapshot loads as one `COPY`, so a single out-of-range line would abort the whole fund's load, not just that row. |
| `notional_value` | `NUMERIC(20,2)` |                                                                 |
| `shares`         | `NUMERIC(20,4)` | CSV "Shares".                                                  |
| `price`          | `NUMERIC(18,6)` |                                                                 |
| `location`       | `VARCHAR(100)`  |                                                                 |
| `exchange`       | `VARCHAR(100)`  |                                                                 |
| `currency`       | `VARCHAR(10)`   |                                                                 |
| `ingested_at`    | `TIMESTAMPTZ`   | Defaults to `now()`.                                           |
| `report_date`    | `DATE`          | Nullable. The provider's own as-of date for the snapshot (iShares' "Fund Holdings as of", Vanguard's `effectiveDate`), the same on every row of a snapshot. It says which date the snapshot describes, which can be weeks before `as_of_date`, and lets ingest skip a fund whose current report is already stored. NULL where the provider gave none that parsed, and on rows stored before the column existed. Added by `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`. |

**Vanguard rows.** Vanguard gives no exchange, currency, notional value or price. So:
`notional_value` and `price` are NULL; `market_value` is in the fund's base currency (USD for
VWCE); `location`, `currency` and, for equity lines, `exchange` are derived from the line's
listing country by `holdings/vanguard_mapping.py`. `exchange` is NULL for a market whose Vanguard
symbols yfinance doesn't use (India, Sweden and others), and on every non-equity line. A US line's
`exchange` is `US Composite`, since Vanguard doesn't say which US exchange. `asset_class` is
`Equity`, `Rights`, `Warrants`, `Cash`, `FX`, `Futures` or `Swaps`, by Vanguard's security type;
`sector` is the GICS sector, in iShares' spelling, and `Cash and/or Derivatives` on non-equity
lines. See [`holdings-providers.md`](holdings-providers.md#vanguard).

Indexes: `(fund_key, as_of_date)` for snapshot lookups, `(holding_ticker)` for cross-fund ticker
lookups (used by `raw_market_data` ingestion to find what to price).

No separate `funds` reference table — `fund_key` is a plain string matching the YAML `key`. Easy to
add later if richer per-fund metadata needs to live in the DB.

**Migrations**: `schema.sql` is applied by `data-store db init` and must stay safe to rerun on
any database, including one mid-upgrade. Every statement is therefore either `IF NOT EXISTS`-
guarded or wrapped in a `DO $$` block testing the precondition itself — a single failing
statement aborts the entire script, so an unguarded migration doesn't just skip its own step, it
takes the rest of the schema with it. The `dividends` → `dividend_events` rename is the case that
forced this: `ALTER TABLE IF EXISTS ... RENAME` still errors when *both* names exist.

**Loading strategy: delete-then-insert per `(fund_key, as_of_date)`**, not upsert. A holdings pull
is a full snapshot replacement for that date — there's no meaningful row-level merge within one
snapshot. This is idempotent on rerun and needs no dedup-view machinery: "latest" is just
`MAX(as_of_date)`. History across dates is preserved automatically (each date is its own partition).

## `raw_market_data`

One row per `(ticker, price_date, source)` — daily OHLCV, dividends, and stock splits for tickers
found in the most recent `etf_holdings` snapshot, plus ETFs, ETCs, commodities, crypto and stocks
tracked directly in the `tracked_tickers` table (not derived from any fund's holdings). Replaces the
former separate `daily_ohlcv`/`dividend_events` tables: one row matches one yfinance
`Ticker.history()` response row exactly, dense rather than filtered — `dividends`/`stock_splits`
are `0` on the overwhelming majority of days, not omitted, because this table's job is to be an
honest, unprocessed landing zone for what the source returned. A later phase derives return
calculations from it; this table does not compute anything.

**Migrating from `daily_ohlcv`/`dividend_events`**: `schema.sql` does not drop them — a `DROP
TABLE` for a table an old deploy might still be using doesn't belong permanently baked into the
idempotent schema file the way the guarded `dividends` → `dividend_events` rename above does,
since (unlike a rename) there's no future state where dropping them is still the correct action
to take again. Drop them yourself, once, after confirming `raw_market_data` is populated
(`backfill-market-data`): `DROP TABLE daily_ohlcv; DROP TABLE dividend_events;`.

| Column         | Type             | Notes                                             |
|----------------|------------------|----------------------------------------------------|
| `ticker`       | `VARCHAR(20)`    | Part of PK. For holdings-derived rows, this is the yfinance-ready ticker (raw `etf_holdings.holding_ticker` plus the exchange suffix resolved via `config/yfinance_exchange_suffixes.yaml`, e.g. `0700.HK`), not necessarily equal to `etf_holdings.holding_ticker` itself. Tracked-ticker rows already store the ticker as configured in `tracked_tickers.yaml`. |
| `price_date`   | `DATE`           | Part of PK.                                         |
| `source`       | `VARCHAR(20)`    | Part of PK, e.g. `'yfinance'`.                      |
| `asset_type`   | `VARCHAR(20)`    | `equity` / `etf` / `commodity` / `crypto` / `etc`. `etc` (Exchange Traded Commodity, e.g. a gold-backed ETC) is kept distinct from `commodity` (raw futures contracts, not tracked yet) since they're different instrument wrappers. Not part of the PK — a descriptive attribute of the ticker, not part of its identity. Validated at the app layer (`config_loader.VALID_ASSET_TYPES`), not a DB `CHECK` constraint. |
| `open`         | `NUMERIC(20,6)`  | Split-adjusted, not dividend-adjusted — see below. In the major currency unit — see below. |
| `high`         | `NUMERIC(20,6)`  | Split-adjusted, not dividend-adjusted — see below. In the major currency unit — see below. |
| `low`          | `NUMERIC(20,6)`  | Split-adjusted, not dividend-adjusted — see below. In the major currency unit — see below. |
| `close`        | `NUMERIC(20,6)`  | **Already split-adjusted by the provider** (see "What `close` actually contains"), not dividend-adjusted. In the major currency unit (see "Prices are in the major currency unit"). The basis for any return calculation this service computes itself — used as-is, with no further split correction. |
| `adj_close`    | `NUMERIC(20,6)`  | yfinance's own blackbox-adjusted close — split *and* dividend adjusted. Stored for reference/validation only; not used for return calculations, since how yfinance derives it isn't documented and has changed defaults across versions before. |
| `volume`       | `BIGINT`         |                                                      |
| `dividends`    | `NUMERIC(20,6)`  | Per-share cash amount, in the same unit as `close`, `NOT NULL DEFAULT 0`. `0` on non-event days rather than filtered out — unlike the old `dividend_events` table, this table mirrors the source dataframe's own dense grain. Retroactively split-adjusted on the same basis as `close`, so the two share one scale and can be added directly. |
| `stock_splits` | `NUMERIC(18,6)`  | Split ratio (e.g. `4.0` for a 4-for-1 split, `0.25` for a 1-for-4 reverse split), `NOT NULL DEFAULT 0` on non-split days. Wider precision than the price columns since ratios can be fractional. Read by `pipeline.ingest_market_data` to detect that a ticker's stored history needs restating — see below. |

### Prices are in the major currency unit

yfinance quotes London, Johannesburg and Tel Aviv listings in minor units: `GBp` (pence), `ZAc`
(cents) and `ILA` (agorot). Ingestion divides `open`, `high`, `low`, `close`, `adj_close` and
`dividends` by 100 for those, using the quote currency yfinance reports with each fetch
(`history_metadata["currency"]`), so every stored price is in the major unit: pounds, rand or
shekels. `volume` and `stock_splits` aren't amounts of money and are stored as fetched. The map
lives in `currency_units.py`.

Why on ingestion rather than on read (IQ-1): the read side doesn't reliably know a ticker's quote
unit. A ticker priced through a fund's holdings has no `tracked_tickers` row, and iShares labels
LSE lines `GBP` where yfinance says `GBp`. The ticker suffix doesn't tell you either, since some
`.L` lines quote in USD or EUR. The fetch knows, for the exact response it came with. A consumer
can then multiply a stored price by an FX rate for `major_currency(...)` directly.

The columns are `NUMERIC(20,6)` rather than `(18,4)` for the same reason: a 4-decimal pence price
needs 6 decimals in pounds to stay exact (2.3456p is 0.023456 GBP). The 14 integer digits are
unchanged. `schema.sql` widens databases created before this change, a guarded per-column
`ALTER` that rewrites the table, so run `db init` with the ingest DAGs paused.

**Rows stored before the change are still in minor units** until they're re-fetched. Repair with
`backfill-market-data --force-refresh --ticker …`, then `calculate-returns --ticker …`. Re-run
the daily ingest only after that: it rewrites the last few days in the major unit, and a history
left half in pence and half in pounds shows a −99% return on the day it switches. The refresh is
idempotent (it re-fetches and upserts), unlike an in-place `UPDATE … / 100`, which divides again
if run twice.

### What `close` actually contains

**`close` is not the price the stock traded at that day.** Despite the service requesting
`auto_adjust=False`, Yahoo's chart endpoint returns OHLCV already adjusted retroactively for every
split up to the present. Verified against stored data:

| Ticker | Date | Stored `close` | Actually traded | Cumulative later splits |
|---|---|---|---|---|
| AAPL | 2020-08-28 | `124.8075` | $499.23 | ×4 (2020-08-31) |
| AAPL | 2014-06-06 | `23.0561` | $645.57 | ×28 (7:1 in 2014, 4:1 in 2020) |

`dividends` is restated the same way — AAPL's 2014-05-08 dividend is stored as `0.1175` against
the $3.29 actually declared, exactly 3.29/28.

Two consequences, both load-bearing:

1. **Return calculations must not apply a split correction of their own.** `close_t /
   close_(t-1) - 1` is already correct across a split. Dividing the prior close by that day's
   split ratio — the intuitive reading of a "raw" price column, and what an earlier draft of the
   returns design specified — double-adjusts and yields a *+313%* return on AAPL's 2020 split day
   instead of the real +3.39%. Confirmed positively as well as by elimination: computing total
   return this way matches Yahoo's independently-derived `adj_close` series to a maximum of
   0.018% (mean 0.00054%) across 5,441 AAPL rows since 2005, which is the then `NUMERIC(18,4)` rounding.
2. **A split invalidates every stored row for that ticker.** See the loading note below.
| `ingested_at`  | `TIMESTAMPTZ`    | Defaults to `now()`.                                |

Index: `(ticker, price_date)` for time-series lookups. No dedicated index on `asset_type` —
low-cardinality, and the existing index already covers the primary lookup pattern; add one later
if a specific "all rows of type X" query pattern needs it.

**Loading strategy: true upsert** (`INSERT ... ON CONFLICT (ticker, price_date, source) DO UPDATE`).
Successive ingestion runs fetch overlapping date windows, and providers sometimes restate recent
values (late settlement adjustments, late-announced or corrected dividends), so overwriting on
rerun is the normal case. `source` is part of the primary key so a second market-data provider can
coexist for the same ticker/date without collision — the schema-level hook for adding sources
beyond yfinance later.

**Daily catch-up after an outage**: the daily `ingest-market-data` flow keeps a rolling recent
window filled (`--days`, default 7). A ticker whose latest stored row *with a close* is older than
that window is fetched from that row instead, up to a year back (`jobs.CATCH_UP_DAYS`,
`pipeline._fetch_windows`), so a run after the DAG was down fills the gap instead of starting a
new hole. A row without a close doesn't count as stored for this: the yfinance source no longer
keeps one at all, and rows stored before that change get re-fetched over. Such a bar is the
in-progress session, which Yahoo appends to a request ending before it, stamped with the last
day requested: on 2026-10-13, 447 rows dated 10-12 held partial 10-13 data. Both rules came from 2026-09: the DAG didn't run from 09-04 to 09-22,
the 09-04 run had stored 09-03 bars without a close for 918 tickers, and the next run's 7-day
window left 09-03..09-14 unrepaired. `market_returns` then read NULL on 09-15 for 921 tickers,
since `compute_returns` can't anchor a return to a missing close.

A ticker with no row with a close at all is fetched from the start of its history
(`UNBOUNDED_EARLIEST_DATE`), not the rolling window. Fetching it the window would give it rows,
and a plain backfill rerun treats any stored row as done (see "Backfill loading pattern" below),
so its history would never be filled. That happened to holdings the 2026-08-20 backfill missed:
in 2026-10, BRK-B, BT-A.L, VOLV-B.ST, 0001.HK, DPLM.L and UNI.MI had 30–39 rows each, while Yahoo
serves history back to 1988–2000 for all six.

*Known limit:* the catch-up starts from a ticker's *latest* close, so it never looks for a hole
behind it. A gap left before this rule existed, or one older than the year limit, needs a one-off
`ingest-market-data --days N` reaching back over it, or a backfill with `--force-refresh`.

**Backfill loading pattern**: deep history is filled separately by `backfill-market-data`
(`pipeline.backfill_market_data`). No schema change and no separate checkpoint table —
`raw_market_data` itself is the checkpoint, via `get_earliest_dates` — but note the table records
*how far back rows exist*, not *how far back we have looked*, so what counts as "already done"
depends on the mode (`pipeline._backfill_window`):

- **No `--earliest-date` (resume, the normal rerun)**: a ticker with any stored row is skipped.
  Sound because a source returns a ticker's whole requested range in one call, so an interrupted
  run leaves each ticker either fully fetched or untouched — never half-done. This is what makes
  resuming cheap.
- **Explicit `--earliest-date`**: fetches the stretch between that date and the ticker's stored
  `MIN(price_date)`, for deliberately reaching further back than a previous run did. Every
  ticker is re-requested, since the table can't say whether the older range was already found
  empty.
- **`--force-refresh`**: re-fetches and rewrites a ticker's whole range, ignoring what is already
  stored. Neither mode above can rewrite an existing row — they only ever extend *below* the
  earliest stored date — so this is the repair path for a history left on two scales (below).

**Post-split history restatement.** Because the provider retroactively rescales a ticker's entire
history (see "What `close` actually contains"), and the daily flow only re-fetches a rolling
window, a split would otherwise leave one ticker's rows on two different scales at once — a step
change at the window boundary indistinguishable from a real several-hundred-percent move, which
would silently poison every derived return. So `ingest_market_data` checks each fetched batch for
a split that isn't stored yet, and saves that ticker only as its full stored range, re-fetched and
written in one transaction (`pipeline._restate_split_histories`). Splits are rare enough that the
cost is negligible.

If that fails, nothing is saved for the ticker: it keeps its last good series and later runs retry.
A restated history with no usable row for a date stored here counts as a failure, because the
stored row would keep the old scale. So a stored split row means the rows before it are on the same scale. See
[`architecture.md`](architecture.md), the post-split restatement's boundary, for the reasoning and
the known limits.

**Exchange-suffix resolution for holdings-derived tickers**: `etf_holdings.holding_ticker` is the
raw, unsuffixed symbol as scraped (e.g. `"0700"`). Both `ingest-market-data` and
`backfill-market-data` resolve it into a yfinance-ready ticker via
`ticker_resolution.resolve_yfinance_ticker`, which looks up `etf_holdings.exchange` in
`config/yfinance_exchange_suffixes.yaml` (a raw exchange string -> yfinance suffix mapping, e.g.
`"Hong Kong Exchanges And Clearing Ltd"` -> `.HK`). An exchange with no entry in that mapping is
not guessed at or sent bare to yfinance (which would silently return zero rows, not an error) —
it's logged as a warning naming the ticker and raw exchange string, and that ticker is skipped for
the run. This resolution happens at fetch time, not at holdings-scrape time, so
`etf_holdings.holding_ticker` stays raw/unmodified and a mapping-table fix takes effect on the next
run with no re-scrape needed.

Before appending the suffix, `resolve_yfinance_ticker` also applies any exchange-specific raw
ticker normalization registered in `ticker_resolution.TICKER_NORMALIZERS` — yfinance's per-market ticker
syntax doesn't always match the raw symbol iShares scrapes (verified against real yfinance data,
not guessed): Hong Kong codes need zero-padding to 4 digits (`"1"` → `"0001.HK"`), London tickers
that already end in `.` must not double it (`"BP."` → `"BP.L"`, not `"BP..L"`), and Nordic/Canadian
share-class tickers need their separator swapped to a hyphen (`"VOLV B"` → `"VOLV-B.ST"`,
`"BBD.B"` → `"BBD-B.TO"`). Separately, `config/yfinance_exchange_suffixes.yaml`'s optional
`ticker_overrides:` section (loaded via `load_ticker_overrides`, same file) holds one-off raw
ticker → final ticker rewrites for cases no general rule covers — either the source's exchange
tagging is simply wrong (e.g. `"HEIA"` tagged under a US exchange but actually needing
`"HEIA.AS"`), or the raw ticker needs a full rewrite (e.g. `"BRKB"` → `"BRK-B"`). An override wins
outright and skips exchange resolution entirely.

Vanguard's symbols are Bloomberg-style, with `/` where iShares writes `.` or a space (`"BRK/B"` →
`"BRK-B"`, `"RR/"` → `"RR.L"`, `"TECK/B"` → `"TECK-B.TO"`, `"DELTA/F"` → `"DELTA.BK"`); the
normalizers handle both spellings. An override is keyed by the raw ticker alone, so it applies to
every provider's line with that symbol; each one present in VWCE's 2026-11-30 snapshot is the
same security there. Unlike iShares', a Vanguard row's `exchange` is derived at ingest (see
"Vanguard rows" above), so a fix to that mapping needs a re-ingest; the next monthly snapshot
brings one.

## `market_returns`

One row per `(ticker, price_date, source)` — the derived, ready-to-chart counterpart of
`raw_market_data`, rebuilt from it by `pipeline.calculate_returns` (`data-store
calculate-returns`). This is the table a portfolio or chart should read; `raw_market_data` stays
the unprocessed landing zone.

| Column                 | Type             | Notes |
|-------------------------|------------------|-------|
| `ticker`                | `VARCHAR(20)`    | Part of PK. Same value as `raw_market_data.ticker`. |
| `price_date`            | `DATE`           | Part of PK. |
| `source`                | `VARCHAR(20)`    | Part of PK, e.g. `'yfinance'`. |
| `split_adjusted_close`  | `NUMERIC(20,6)`  | Copied verbatim from `raw_market_data.close`, so in the major currency unit, which is already split-adjusted by the provider (see `raw_market_data`, "What `close` actually contains"). This is the chart column. Denormalised on purpose so a chart query needs no join back to `raw_market_data`. |
| `future_split_factor`   | `NUMERIC(30,15)` | Product of every split ratio strictly *after* this date (`1.0` for every date after a ticker's last split). Not otherwise derivable from a single row, and self-verifying against `raw_market_data.stock_splits`. Never legitimately `0` — see "Why the scale is 15" below. |
| `price_return`          | `NUMERIC(18,8)`  | `close_t / close_(t-1) - 1`. Nullable — `NULL` on a ticker's first stored date, where no prior close exists, or when the row is flagged as an implausible single-day return — see "Implausible single-day returns are suppressed, not corrected" below. **No split term** — see below. |
| `dividend_return`       | `NUMERIC(18,8)`  | `dividends_t / close_(t-1)`. `0` (not `NULL`) on a non-dividend day; `NULL` on the series-anchor row, or when the row is flagged as an implausible single-day return — see below. |
| `simple_return`         | `NUMERIC(18,8)`  | `(close_t + dividends_t) / close_(t-1) - 1`. Always equals `price_return + dividend_return` exactly when both are non-null — kept as its own column for query convenience, computed in the same pass so the two can never drift apart. This is the number to display directly (`"+2.3% today"`). Nullable — same two cases as `price_return`. |
| `log_return`            | `NUMERIC(18,8)`  | `ln((close_t + dividends_t) / close_(t-1))`, equivalently `ln(1 + simple_return)`. What gets summed across days for a cumulative/charted return, since log returns compound additively and simple returns don't. Nullable — same two cases as `price_return`. |
| `calculated_at`         | `TIMESTAMPTZ`    | Defaults to `now()`; also bumped on every upsert, so it reflects the last rebuild, not the first. |

Index: `(ticker, price_date)`, same rationale as `raw_market_data`'s.

**Why `future_split_factor`'s scale is 15.** Cumulative *reverse* splits drive this column
towards zero, and the original `NUMERIC(18,6)` bottomed out at `1e-6`. `BMPS.MI` has four reverse
splits (`0.01 x 0.05 x 0.01 x 0.01`) that multiply out to `5e-8`, so 3,814 of its rows stored
`0` — which reads as a valid factor rather than a missing one, and silently zeroed the
`split_adjusted_close x future_split_factor` derivation below. Measured across the real 1,278-ticker
dataset the column has to span `5e-8` to `1e4`; `NUMERIC(30,15)` covers `1e-15` to `1e15`, roughly
seven decimal orders of headroom below today's worst case. Fifteen fractional digits is also as
much as the `float64` the factor is computed in can distinguish, so a wider scale would store
false precision rather than more information.

No fixed scale is underflow-proof, so the scale is paired with a guard:
`returns/repository.py`'s `_NUMERIC_MIN_MAGNITUDE` warns about and skips a row whose factor would
still round to zero, rather than storing an indistinguishable `0`. That lower bound applies only
to this column — every other numeric column here is a return, for which exactly `0` is a flat day
rather than a defect.

**No stored as-traded price column, deliberately.** An earlier design also stored
`as_traded_close` — the genuinely raw, historically-traded price (`split_adjusted_close ×
future_split_factor`), for reconciling against brokerage statements and filings, which quote
prices as actually traded. Dropped before merge: nothing in this service reads it (not the
return formulas, not the charting use case that motivated `split_adjusted_close`), it's a
one-multiplication derivation from two columns already stored, and its only justification was a
brokerage-transaction-reconciliation feature `portfolio` doesn't have yet. If that need arises,
compute it in the query that needs it — `split_adjusted_close * future_split_factor` — rather
than paying to store and maintain a column with no current reader. It also carried a correctness
caveat worth avoiding: it would only be right if every split between a date and today were
present in `raw_market_data`, which is exactly what the post-split history restatement
(`raw_market_data`, "Post-split history restatement") exists to guarantee, but is a sharper edge
than a table with no consumers should carry.

**Why there is no split term in the return formulas.** The obvious-looking design — divide the
prior day's close by that day's split ratio before comparing — assumes `close` is the as-traded
price. It isn't (see `raw_market_data`, "What `close` actually contains"): the provider already
retroactively split-adjusts `close`, so that correction double-adjusts and produces a
triple-digit fake return on every split day. Confirmed against real AAPL data before this
shipped: the corrected formula above matches Yahoo's independently-derived `adj_close` series to
a maximum 0.018% (mean 0.00054%) over 5,441 rows spanning two splits and 21 years — the then
`NUMERIC(18,4)` rounding, not coincidence.

**Implausible single-day returns are suppressed, not corrected.** A 460-row / 45-ticker
investigation against the real dataset found `abs(simple_return) > 100%` in a single day, and
root-caused all of them:

- **428 rows (~35 tickers)**: the return spans a day where `raw_market_data.volume = 0`, either
  on the return's own date or the immediately preceding one. On these no-trade days (mostly
  exchange holidays), the provider's `close` is a garbage value at a roughly-constant-but-wrong
  per-ticker scale rather than a real quote — e.g. `ULVR.L` prints ~52x on 51 of its 52 such
  rows, all on UK bank holidays with `volume = 0`.
- **15 rows (6 tickers)**: `dividends` alone implies a >100% one-day yield while the price barely
  moved — a dividend-field magnitude glitch, unrelated to volume.
- **17 rows (15 tickers)**: no mechanical signature (real volume both days, no dividend
  anomaly) — a genuine mix of likely-real moves (e.g. a biotech catalyst day) and likely-still-
  defective ones. These are **deliberately left untouched**: a reader querying `market_returns`
  for extreme returns should know some known-suspect rows remain by design, not by oversight.

`returns/calculator.py`'s `compute_returns` nulls `price_return`, `dividend_return`,
`simple_return`, and `log_return` together (never just one, to keep the
`simple_return == price_return + dividend_return` invariant intact) whenever a row's
`simple_return` exceeds `_IMPLAUSIBLE_RETURN_THRESHOLD` (100%) **and** either its own or the
prior day's `raw_market_data.volume` is exactly `0`, or `dividend_return` alone exceeds the same
threshold. A `NULL` volume is not treated as zero — the signature confirmed by the investigation
is specifically `volume = 0`, not "volume missing."

Two things this does **not** do, worth stating plainly:

- It never touches `raw_market_data` or `split_adjusted_close`. A price chart built from
  `split_adjusted_close` will still show the garbage spike on these dates (e.g. `ULVR.L`'s ~52x
  print) even though the *return* computed across it is now suppressed — this fix addresses
  returns, not the underlying price.
- It has a false-positive risk it doesn't try to eliminate: a genuine trading halt and
  reopening (zero volume on the halt day, a real large move the next day) would also be nulled.
  The 93% concentration found in the investigation is why this trade-off was accepted rather
  than building a more targeted (and more complex) halt-vs-defect detector.

**Loading strategy: full rebuild, not incremental append or upsert-on-new-rows-only.**
`calculate_returns` recomputes and upserts every row for the tickers it's asked about, every
run. A split retroactively changes the correct value of `future_split_factor` for every earlier
date of that ticker — an incremental design that only appended new dates would serve stale, wrong
values for the rest of the series after a split, which is worse than recomputing everything on a
cadence generous enough to be cheap (the full 8.95M-row table rebuilds in minutes, not hours).

**Known limitation: upsert never deletes.** The loader only ever inserts or updates, so a row
that stops being produced is left behind at whatever value it last held. Three paths reach that
state, not one:

- A row is removed from `raw_market_data` (not a normal occurrence today).
- `compute_returns` drops a row whose `close` is missing or non-positive.
- `save_market_returns` skips a row whose computed value is out of range for its column.

The last two are live on real data — a full rebuild of the dev database drops tens of rows per
batch for non-positive/missing `close`. In all three cases "full rebuild self-heals" holds for
changed and added rows, but not for rows that disappear from the output: a previously written
`market_returns` row for that `(ticker, price_date, source)` survives the rebuild untouched, and
its `calculated_at` still advances only when it *is* rewritten, so staleness isn't visible from
the row itself. Cleaning this up needs a delete pass keyed on what the rebuild actually wrote —
not implemented here.

**Batched by ticker, not one table-wide query.** `raw_market_data` is 8.95M rows across 1,278
tickers, and this can run inside an Airflow worker. Returns are purely per-ticker (see
`returns/calculator.py`), so `pipeline.calculate_returns` batches a few hundred tickers at a time
(`returns/repository.py`'s `iter_price_series`, `RETURNS_BATCH_SIZE = 250`) and isolates a batch's
save failure from the batches around it, the same failure-isolation pattern `raw_market_data` uses
per ticker. Measured on a full unfiltered rebuild of the real dev data: ~3.5GB peak RSS, 3m28s —
bounded and well short of what one unbatched DataFrame over the whole table would need, but
notably more than a naive per-column `float64` estimate suggests, since `save_market_returns`'s
row-by-row `COPY` staging (mirroring `save_raw_market_data`'s) allocates a Python object per cell
per row. Acceptable for an on-demand/scheduled rebuild; revisit the batch size or the `COPY`
staging loop if this needs to run somewhere more memory-constrained than a modern worker.

**No ticker resolution or config coupling.** Unlike the pricing flows, `calculate_returns`
doesn't read `etf_holdings` or any config file — it operates on exactly what's already stored in
`raw_market_data`, discovering both sources (`SELECT DISTINCT source`) and tickers
(`SELECT DISTINCT ticker`) from the data itself. This also means it keeps working for a source
that has since been retired but still has stored rows.

**Precision inherited from `raw_market_data`, not improved on.** `split_adjusted_close` copies
`raw_market_data.close` directly, so a return inherits its scale. Both are `NUMERIC(20,6)` since
IQ-1 (see "Prices are in the major currency unit"). Rows stored under the old `NUMERIC(18,4)`
keep their 4-decimal values until re-fetched: `PLS.AX`'s sub-cent `0.0093`, for example, still
has two significant figures, and returns computed from it inherit the same quantisation.

## `fx_rates`

One row per `(base_currency, quote_currency, rate_date, source)` — a daily currency-conversion
rate fetched from yfinance, for every currency configured in `config/currencies.yaml`, plus the
currency of every enabled `tracked_tickers` row (minor units such as `GBp` mapped to their major
currency), against that file's `base_currency`. A separate table from `raw_market_data`, deliberately: an FX rate
has no OHLC, dividends, or splits, and forcing that shape onto it would mix currency-conversion
lookups with `raw_market_data`'s unrelated split-restatement machinery for no benefit — nothing
here needs a price chart, just a single daily number to convert with.

| Column           | Type            | Notes                                                     |
|------------------|-----------------|--------------------------------------------------------------|
| `base_currency`  | `VARCHAR(3)`    | Part of PK. The `base_currency` from `config/currencies.yaml` (e.g. `EUR`) at the time this row was fetched. |
| `quote_currency` | `VARCHAR(3)`    | Part of PK. Any other enabled currency from that file (e.g. `USD`).  |
| `rate_date`      | `DATE`          | Part of PK.                                                   |
| `source`         | `VARCHAR(20)`   | Part of PK, e.g. `'yfinance'`. Same rationale as `raw_market_data.source` — a second FX provider can coexist for the same pair/date without collision. |
| `rate`           | `NUMERIC(18,8)` | Units of `quote_currency` per 1 unit of `base_currency` — standard FX quoting convention, and exactly what the source ticker returns: pair `(EUR, USD)` fetches yfinance ticker `EURUSD=X`, whose `Close` is USD per 1 EUR, stored here verbatim as `rate`. To convert an amount from `quote_currency` to `base_currency`, divide by `rate`; the other direction, multiply. |
| `ingested_at`    | `TIMESTAMPTZ`   | Defaults to `now()`.                                          |

Index: `(rate_date)` for "give me every pair's rate on date X" lookups — the primary key already
covers "give me this pair's history".

**No cross-rates stored.** A rate between two non-base currencies (e.g. GBP → CHF) is not fetched
or stored directly — it's derived downstream by division through the shared base
(`rate(GBP, CHF) = rate(EUR, CHF) / rate(EUR, GBP)` when `EUR` is the base). This keeps the
number of yfinance tickers fetched at `len(currencies) - 1` rather than every directed pair, and
avoids the sparser data some exotic direct crosses have on yfinance.

**Loading strategy: true upsert** (`INSERT ... ON CONFLICT (base_currency, quote_currency,
rate_date, source) DO UPDATE`), same rationale as `raw_market_data`: successive ingestion runs
fetch overlapping date windows, and a provider may restate a recent rate.

**Daily catch-up after an outage**: same rule as `raw_market_data`'s. A pair whose latest stored
`rate_date` is older than `ingest-fx-rates`' window is fetched from that date, up to a year back
(`get_latest_fx_dates`), and a pair with nothing stored is fetched from the start of its history.
The 2026-09 outage left every pair without rates for 09-04..09-14, the same hole, with the same
known limit.

**Backfill loading pattern**: identical in shape to `raw_market_data`'s — `data-store
backfill-fx-rates` fills the stretch of history each pair is still missing, using `fx_rates`
itself as the checkpoint (`get_earliest_fx_dates`, the FX equivalent of `get_earliest_dates`). The
same three modes apply (resume / reach further back via `--earliest-date` / `--force-refresh`),
for the same reasons documented under `raw_market_data`'s "Backfill loading pattern" above — FX
rates have no split-restatement concern, so `--force-refresh` exists here only for symmetry and
general repair, not a specific known failure mode the way it does for `raw_market_data`.

## `risk_free_rates`

One row per `(series, rate_date, source)`: a daily euro overnight rate as the ECB publishes it.
The risk measures' risk-free series `rf_eur` (spec `docs/domain/risk.md` §4.1) is €STR from
2019-10-01 and EONIA − 0.085 pp before that, back to 1999-01-04. This table holds the two inputs
to that join, not the joined series.

| Column        | Type           | Notes |
|---------------|----------------|-------|
| `series`      | `VARCHAR(20)`  | Part of PK. Our own name for the series, `'estr'` or `'eonia'`. The ECB's series keys are pinned in `risk_free/ecb_source.py` (`ECB_SERIES`), so a key change at the ECB is a code change, not a data migration. |
| `rate_date`   | `DATE`         | Part of PK. The day the rate applies to (the ECB's `TIME_PERIOD`), not the day it was published. €STR for day T is published on T+1. |
| `source`      | `VARCHAR(20)`  | Part of PK, `'ecb'`. Same reason as `fx_rates.source`: a second provider (FRED republishes €STR) could coexist without colliding. |
| `rate`        | `NUMERIC(8,4)` | The published value as it stands: an annualised percentage on an ACT/360 basis (`-0.549` means −0.549% a year). Negative rates (2014–2022) are stored as-is, never floored. The ECB publishes 3 decimal places. |
| `ingested_at` | `TIMESTAMPTZ`  | Defaults to `now()`. |

No index beyond the PK. The one read, a series over a date range, is the PK's own order.

**Rows exist only for published days.** €STR is published on TARGET2 business days, so there are
no rows for weekends or holidays. Filling those gaps (the latest rate on or before each day) is
portfolio's job under §4.1's convention, not this table's.

**Why a table of its own.** `macro_indicator_rates` was the other candidate. When this table was
added, its key had no series code, so €STR and EONIA would have collided on the same date, and its
`rate_value` was always a year-over-year change, a different quantity from an annualised interest
rate. MC-1 has since added a series code and a `measure` to it.

**Why the rates are stored raw and joined on read.** Each stored number can be checked directly
against the ECB's own page. The −0.085 pp spread lives once, as a named constant in the read path
(`risk_free/splice.py`'s `EONIA_SPREAD`, served by `GET /rates/risk-free`), not baked into
5,000 stored EONIA rows. EONIA rows after 2019-09-30 are kept too: by
then EONIA was itself €STR + 8.5 bp, which makes them a check on the spread.

**Series keys, verified against the ECB Data Portal API on 2026-10-20:**

| `series` | ECB key | Published range | Check value |
|----------|---------|-----------------|-------------|
| `estr`   | `EST.B.EU000A2X2A25.WT` (volume-weighted trimmed mean) | 2019-10-01 → today | 2019-10-01 = −0.549 |
| `eonia`  | `EON.D.EONIA_TO.RATE` | 1999-01-04 → 2021-12-31 (discontinued) | 2019-10-01 = −0.464, which is €STR + 0.085 |

**Loading strategy: true upsert** (`INSERT ... ON CONFLICT (series, rate_date, source) DO
UPDATE`), the same as `fx_rates`: the daily window refetches days that are already stored, and
the ECB can republish a day's €STR.

**There's no separate backfill.** `ingest-risk-free-rates` fetches a series' whole history when
none of it is stored, and the whole history is small (about 7,700 rows in two requests). After
that, €STR is refetched over a rolling window, with the same outage catch-up as `fx_rates`.
EONIA is closed, so once it is stored it is skipped. The one gap: to refetch EONIA, delete its
rows first.

## `regimes`

One row per unique regime identifier — a historical market/economic event or condition (recession,
bear market, monetary policy cycle, commodity shock, geopolitical event) annotated with its scope
(US equity, global, Euro area, etc.), dimension (business cycle, drawdown, inflation, etc.), date
range, severity, and source citation. A reference table for backtesting and analysis queries like
"what was the drawdown during the GFC?".

| Column        | Type            | Notes                                                       |
|---------------|-----------------|---------------------------------------------------------------|
| `regime_id`   | `VARCHAR(50)`   | Natural key, e.g. `'gfc'`, `'us_rec_2007'`, `'spx_bear_1980'`. |
| `dimension`   | `VARCHAR(30)`   | Category: `'business_cycle'`, `'drawdown'`, `'inflation'`, etc. |
| `scope`       | `VARCHAR(20)`   | Geographic or market scope: `'US'`, `'Global'`, `'EA'`, `'SPX'`, etc. |
| `name`        | `VARCHAR(200)`  | Human-readable title, e.g. `'Great Recession'` or `'COVID recession'`. |
| `start_date`  | `DATE`          | Regime start, required.                                      |
| `end_date`    | `DATE`          | Regime end, nullable — ongoing regimes have no end date.    |
| `known_from`  | `DATE`          | Date this regime was identified/announced, nullable — some historical regimes are defined only in retrospect. |
| `severity`    | `VARCHAR(20)`   | Scalar severity: `'mild'`, `'moderate'`, `'severe'`, `'extreme'`, nullable. Validated at app layer, not a DB `CHECK`. |
| `source`      | `VARCHAR(50)`   | Citation/authority: `'NBER'`, `'CEPR-EABCDC'`, `'manual_approx'`, etc., required. |
| `notes`       | `TEXT`          | Free-form annotations, nullable.                             |
| `ingested_at` | `TIMESTAMPTZ`   | Defaults to `now()`.                                         |

Indexes: `(dimension, scope)` for queries like "all EA recessions", `(start_date)` for date-range
joins against price data.

No surrogate key — `regime_id` is the natural key and stable across reruns.

**Loading strategy: full sync (DELETE then COPY), not upsert.** The source is a hand-curated
CSV (`config/regimes.csv`, gitignored). Each `ingest-regimes` run replaces the entire table from
the current CSV. Unlike append-only event tables like `raw_market_data`, regime definitions can
be edited, split, merged, or removed as curation improves — the DB should mirror the file exactly,
not accumulate stale rows. Full-sync design is simple, idempotent, and enforces the invariant:
"the DB always matches the source file".

**Ingestion**: runs daily via the `daily_pipeline` DAG's `ingest_regimes` task, alongside market
data ingest. Since the CSV is hand-curated and rarely changes, most days this just replaces the
table with the same rows; it can still be triggered manually via `data-store ingest-regimes` right
after editing the CSV, without waiting for the next scheduled run.

## `raw_macro_indicators`

One row per `(source, indicator_code, region, observation_date)` — US inflation, growth and labour from FRED and
euro-area inflation, growth, labour and sentiment from Eurostat, landed exactly as each source
returned it.
Deliberately a raw landing zone, the same role `raw_market_data` plays for prices: FRED's
`CPIAUCSL`/`GDPC1` are index/level series, not rates, while Eurostat's `prc_hicp_minr`/
`namq_10_gdp` (queried at the specific dimension slice that is already a year-over-year rate) are
rates already — this table stores both exactly as-is rather than deciding at ingest time which
representation is "the" inflation or growth number. `macro_indicator_rates` below is the
derived counterpart, one series per raw series, each labelled with its `measure`.

| Column             | Type            | Notes |
|---------------------|-----------------|-------|
| `source`            | `VARCHAR(20)`   | Part of PK. `'fred'` / `'eurostat'` / `'ecb'`. |
| `indicator_code`    | `VARCHAR(50)`   | Part of PK. Stable series identifier declared in the catalogue, e.g. `CPIAUCSL`, `GDPC1`, `prc_hicp_minr`. Distinct filtered slices of a dataset use distinct identifiers: core HICP is `prc_hicp_minr_core`, a second slice of headline HICP's dataset. |
| `region`            | `VARCHAR(10)`   | Part of PK. `'US'` (the configured FRED region), `'EA'` (Eurostat EA21 or ECB U2, depending on source), or a country's Eurostat geo code (`'DE'`, `'FR'`, ... — not always the ISO2 code; Greece is `'EL'`). |
| `observation_date`  | `DATE`          | Part of PK. Observation day for daily series, period start for monthly and quarterly series. |
| `indicator_type`    | `VARCHAR(20)`   | Not part of PK — descriptive, like `raw_market_data.asset_type`. Categories include `'inflation'`, `'growth'`, `'labour'`, `'sentiment'`, `'expectations'`, `'policy_rate'` and `'yield'`. Names the *concept* the series feeds, not the shape of this row's `value` — `GDPC1` is tagged `'growth'` even though the stored value is a level, not a rate; `unit` is what tells a reader that. |
| `frequency`         | `VARCHAR(10)`   | `'daily'` / `'monthly'` / `'quarterly'`. |
| `value`             | `NUMERIC(20,6)` | The source's value at the column's precision. Never compare two rows' `value` without checking `unit` first — they are not automatically on the same scale. |
| `unit`              | `VARCHAR(100)`  | The source's own description of what `value` is, e.g. `'Index 1982-1984=100, seasonally adjusted'` (FRED CPI), `'Annual rate of change (HICP, all-items)'` (Eurostat HICP). |
| `ingested_at`       | `TIMESTAMPTZ`   | Defaults to `now()`. |

Index: `(region, indicator_type)` for cross-cutting queries like "every inflation series for DE".

**ECB maps `EA` to `U2`**, the changing composition of the euro area. The deposit facility
rate (`DFR`) and AAA government spot yields (`AAA_2Y`, `AAA_10Y`) use the provider's daily
observations. As with US rates, missing days remain gaps. The raw numeric column rounds
high-precision yields to six decimal places.

**The Eurostat dimension codes in the catalogue were verified against its live SDMX API.** HICP
(`prc_hicp_minr`) uses `unit=RCH_A` ("Annual rate of change") and `coicop18=TOTAL` ("All-items
HICP"); GDP uses
`unit=CLV_PCH_SM` ("Chain linked volumes, percentage change compared to same period in previous
year"), `na_item=B1GQ` ("GDP at market prices"), and `s_adj=SCA` ("Seasonally and calendar
adjusted"). Each spec isolates one already-YoY-comparable series per dataset; `namq_10_gdp`
without all three pinned would also match quarter-on-quarter, non-adjusted, or non-GDP rows.

The other euro-area series pin every dimension of their dataset the same way, all with
`geo=EA21`:

- **Core HICP** (`prc_hicp_minr_core`, dataset `prc_hicp_minr`): `unit=RCH_A` and
  `coicop18=TOT_X_NRG_FOOD` ("Overall index excluding energy, food, alcohol and tobacco"). It
  shares headline HICP's dataset, so it has its own `indicator_code`; sharing one would make the
  two slices overwrite each other.
- **Industrial production** (`sts_inpr_m`): `indic_bt=PRD` (production volume),
  `nace_r2=B-D` (industry except construction), `unit=PCH_SM` (change on the same period a year
  earlier) and `s_adj=CA` (calendar adjusted). Eurostat publishes this rate calendar adjusted
  only, with no seasonally adjusted version: comparing a month with the same month a year earlier
  already removes the seasonal pattern. It's stored as reported, like HICP, rather than computed
  from the seasonally adjusted index the way FRED's `INDPRO` is.
- **Unemployment** (`une_rt_m`): `unit=PC_ACT` (percentage of the labour force), `s_adj=SA`,
  `age=TOTAL` and `sex=T`. Stored as a `level_pct`, like FRED's `UNRATE`.
- **Economic Sentiment Indicator** (`ei_bssi_m_r2`): `indic=BS-ESI-I` and `s_adj=SA`. The
  dataset has no unit dimension; the value is an index scaled to a long-term average of 100.
  Stored as an `index`. It's a free stand-in for PMIs, which are proprietary.

**`prc_hicp_manr` is frozen at December 2025.** From the January 2026 data on, Eurostat classifies
HICP under ECOICOP version 2 for the whole series and publishes it as `prc_hicp_minr`, whose
all-items code is `coicop18=TOTAL` rather than `coicop=CP00`. Every dataset in the version-1
HICP family is frozen the same way. Because a changed source gets a new `indicator_code`, the
two are separate series: the catalogue ingests `prc_hicp_minr` and keeps `prc_hicp_manr` with
`enabled: false`, so rows already stored under it keep their treatment. The restated history
matches the frozen one in 290 of 301 common months for EA20, and differs by 0.1 point in the
rest.

An existing stored series identity represents a fixed provider series and filter slice.
A changed provider code or filter definition requires a new `indicator_code`. Preserve the old
catalogue entry with `enabled: false` to retain its calculated history. Upserts under the old
identity would otherwise preserve older observations outside the new series' coverage.
The one exception is a new slice that restates every date the old one had: one re-ingest then
overwrites every stored row, so nothing of the old slice survives.

**Eurostat maps `EA` to `EA21`.** Bulgaria joined the euro on 1 January 2026, and Eurostat is moving its
fixed-composition euro-area aggregate from `EA20` to `EA21`. `une_rt_m` publishes only `EA21`,
and `ei_bssi_m_r2` froze `EA20` at December 2025, so an `EA20` series can fail or stop updating
without an error. The loader therefore requires `geo: [EA21]` for an enabled `EA` series. A
disabled one may keep `EA20`, the slice its stored history came from: `prc_hicp_manr` has no
`EA21` slice, and a disabled entry is never fetched, so it can't go stale.

`prc_hicp_minr` and `namq_10_gdp` kept their `indicator_code`s through the switch, under the
exception above. For both, `EA21` covers exactly the dates `EA20` did (from 2000-12 and
1996-Q1). Against `EA20` it is identical in 278 of 312 months for headline HICP, 283 of 312 for
core HICP and 114 of 123 quarters for GDP, and never more than 0.1 point apart (one rounding
step at Eurostat's one decimal). The integration test
`test_moving_a_series_from_ea20_to_ea21_under_its_code_leaves_no_ea20_rows` pins the overwrite.
`EA21` is preferred to Eurostat's changing-composition `EA` because a long-run chart should
cover one set of countries throughout.

**Loading strategy: true upsert** (`INSERT ... ON CONFLICT (source, indicator_code, region,
observation_date) DO UPDATE`), same rationale as `raw_market_data`: FRED and Eurostat both
restate recent figures (a GDP "flash" estimate later revised, a late-corrected CPI print), so
overwriting on rerun is the normal case. No point-in-time vintage tracking — the latest fetched
value always wins, and an earlier revision is not retained.

## `macro_indicator_rates`

One row per `(source, indicator_code, region, observation_date)`: one series per stored indicator code and
region, the derived counterpart of `raw_macro_indicators`, rebuilt from it by
`calculate-macro-indicator-rates`, mirroring how `calculate-returns` rebuilds `market_returns`
from `raw_market_data`.

**Why the series code is in the key.** Several series of one kind can exist for one region:
headline and core CPI are both US inflation. Until MC-1 the key was `(source, region,
indicator_type, observation_date)`, which held one series per type and region, so the calculator
had to skip any region with two. The key now matches `raw_macro_indicators`' own, so every raw
series has exactly one rates series.

| Column               | Type             | Notes |
|-----------------------|------------------|-------|
| `source`              | `VARCHAR(20)`    | Part of PK. |
| `indicator_code`      | `VARCHAR(50)`    | Part of PK. The declared series identifier, as in `raw_macro_indicators`. |
| `region`              | `VARCHAR(10)`    | Part of PK. |
| `indicator_type`      | `VARCHAR(20)`    | The series' category: `'inflation'`, `'growth'`, `'labour'`, `'sentiment'`, `'expectations'`, `'policy_rate'` or `'yield'`. Copied from `raw_macro_indicators`. Not part of the key: it groups series, it doesn't identify one. |
| `measure`             | `VARCHAR(20)`    | What `rate_value` is: `'yoy_pct'` (a year-over-year percentage change), `'level_pct'` (a rate that is itself a percentage, such as unemployment, a policy rate or a yield) or `'index'` (an index level, such as a sentiment survey). Values from different measures are not comparable. Validated in code (`macro/series.py`), not by a `CHECK`, so a new measure needs no migration. |
| `observation_date`    | `DATE`           | Part of PK. |
| `frequency`           | `VARCHAR(10)`    | |
| `rate_value`          | `NUMERIC(18,8)`  | The series' value in its `measure`, e.g. `3.2` means 3.2%. Unemployment and daily rates, yields and expectations use `level_pct`. YoY was chosen as the target for inflation and growth because Eurostat's chosen dimension slices are already a YoY rate by construction (see above), so it is the one metric both sources can express without this service inventing an annualization convention neither reports natively. |
| `calculation_method`  | `VARCHAR(30)`    | `'source_reported'` (copied straight through) or `'yoy_pct_change'` (computed from a level series: `(value_t / value_prior_year - 1) * 100`, matching the same calendar month or quarter in the prior year). Traceability for how the number was derived, the same spirit as `market_returns` documenting its formulas. |
| `calculated_at`       | `TIMESTAMPTZ`    | Defaults to `now()`, bumped on every rebuild. |

Index: `(region, indicator_type)`, same rationale as `raw_macro_indicators`'s.

**Each series declares its own treatment.** `measure` and `calculation_method` come from the
series' entry in `config/macro_series.yaml`, keyed by source and indicator code. Disabled entries
retain their treatments, so their stored raw data still produces rates.
FRED serves both levels that need a YoY change (CPI, PCE, GDP, industrial production and payrolls)
and rates that pass through (unemployment and the daily series). A series in `raw_macro_indicators` with no declared treatment gets no rates. The run
warns about it and reports it in `series_without_rates`, which counts every raw series with no
row stored, including one whose values were all out of range for the column.

**Migration from the pre-MC-1 table: drop and recreate.** The new `NOT NULL indicator_code`
can't be filled in for old rows, so `schema.sql` drops the table when it lacks that column and
creates the new one. Nothing is lost, because the table is a full rebuild: run `data-store db
init`, then `data-store calculate-macro-indicator-rates`.

**A level series omits observations without a matching prior-year period.** This includes the
first year of observations and periods whose prior-year value is missing. Comparing calendar
periods keeps gaps in provider history from shifting the YoY calculation. Unlike `market_returns`'s first-row-per-
ticker `NULL`, this table simply omits those rows: there is no `simple_return ==
price_return + dividend_return`-style cross-column invariant here that a `NULL` row needs to
participate in, so dropping and nulling carry the same practical meaning.

**Loading strategy: full rebuild**, not incremental — mirrors `market_returns`. Unlike that
table's 8.95M rows, this is a few hundred rows total (a handful of series × a handful of regions
× decades of monthly/quarterly history), so a full rebuild needs no batching; it runs in one pass
every time `calculate-macro-indicator-rates` is invoked, and a revised raw value always
propagates. Unlike `market_returns`, which upserts, each run deletes every row and writes the new
set in one transaction, so a row the rebuild no longer produces can't linger. Changing a series
from `source_reported` to `yoy_pct_change`, for example, removes its first year rather than
leaving it under the old `measure`. A failed run rolls back and keeps the previous rates.

## `tracked_tickers`

One row per `(ticker, source)` priced directly rather than through a fund's holdings, plus how far
that ticker is through onboarding. It replaces `config/tracked_tickers.yaml` as the list the
pricing flows read, so that a user or an admin can add a ticker without editing a file on the
server (`tasks.md`, the ticker-onboarding chunk). The YAML stays as the platform's default list and
is synced into this table.

**Who reads it**: market data ingest and backfill, after syncing the YAML in. The daily ingest
takes only `enabled` rows whose `status` is `ready`, and backfill every `enabled` row. See
`architecture.md`, "Ticker resolution", for why the ingest has to wait for `ready`.

| Column            | Type           | Notes |
|-------------------|----------------|-------|
| `ticker`          | `VARCHAR(20)`  | Provider-ready ticker, the same spelling and width as `raw_market_data.ticker`. For a requested ticker, the provider's own canonical spelling (yfinance's `history_metadata["symbol"]`), not what the user typed. |
| `source`          | `VARCHAR(20)`  | Defaults to `'yfinance'`. Part of the PK, as on every other ticker-keyed table, so a second provider can coexist. Config rows take it from the YAML's `price_source`. |
| `isin`            | `VARCHAR(12)`  | Optional operator-verified share-class identifier. Multiple listings may share it. The database checks uppercase format and the CLI checks the digit. Existing rows start null. |
| `display_name`    | `VARCHAR(200)` | From the YAML, or the provider's long name (short name when the long one is missing). |
| `asset_type`      | `VARCHAR(20)`  | One of `config_loader.VALID_ASSET_TYPES`. Validated in code, not a DB `CHECK`, so adding a type needs no DDL. |
| `currency`        | `VARCHAR(10)`  | Nullable. The provider's currency **verbatim**, including minor units such as `GBp` (pence) — wider than a 3-letter code for that reason. Set by the lookup for a requested ticker; a config row has none until onboarding fills it. |
| `exchange`        | `VARCHAR(50)`  | Nullable. The provider's exchange name, for display only. |
| `origin`          | `VARCHAR(10)`  | `'config'` (owned by the YAML) or `'request'` (added by a user or admin). |
| `status`          | `VARCHAR(12)`  | `'pending'`, `'backfilling'`, `'ready'` or `'failed'`. |
| `enabled`         | `BOOLEAN`      | Defaults to `true`. A disabled row is neither onboarded nor priced; its data stays. |
| `attempts`        | `SMALLINT`     | Defaults to `0`. Onboarding attempts so far. |
| `next_attempt_at` | `TIMESTAMPTZ`  | Nullable. When a failed attempt may be retried (backoff). |
| `last_error`      | `TEXT`         | Nullable. Why the last onboarding attempt failed. |
| `requested_by`    | `UUID`         | Nullable. The `auth` user id that requested it; `NULL` for a ticker that came from the YAML. No FK — `auth` is another database, the same as `portfolio`'s `ticker_mappings.updated_by`. |
| `requested_at`    | `TIMESTAMPTZ`  | Defaults to `now()`. When the row was created. |
| `ready_at`        | `TIMESTAMPTZ`  | Nullable. When onboarding last finished. |
| `updated_at`      | `TIMESTAMPTZ`  | Defaults to `now()`; moves on every write. |

Indexes: `(requested_by, requested_at)` for counting a user's requests over the last 24 hours (the
daily limit), and a partial index on `status` for `pending`/`backfilling` rows, so finding
onboarding work never scans the whole table.

**No `CHECK` constraints on `origin` and `status`.** Their allowed values are named once in
`tracked_tickers/repository.py` (`ORIGIN_*`, `STATUS_*`), and this service already validates
vocabulary like this in code rather than in DDL (`asset_type`, `regimes.severity`).

**Loading strategy: two writers, split by column ownership.**

- **The YAML owns what a config ticker *is***: `display_name`, `asset_type`, `enabled`, and
  `origin`. `sync_config_tickers` (`ticker_onboarding.py`) inserts a YAML ticker the table lacks
  as `origin='config', status='pending'`, and rewrites those four fields on one it has.
  - Naming a ticker a user requested first makes it a config row, because the operator's file
    is authoritative for every ticker it names.
  - It never touches onboarding state (`status`, `attempts`, `requested_by`), so a sync can't
    undo a backfill or erase who asked first.
  - A config row whose ticker has left the YAML is **left as it is**, with a warning. Deleting
    it would cut its price history off from anything that follows it, and disabling it would
    guess at intent; `enabled: false` in the YAML is the explicit way to stop pricing a ticker.
- **Onboarding owns the rest**: `status`, `attempts`, `next_attempt_at`, `last_error`,
  `ready_at`, and `currency`/`exchange` for a config row, which the YAML doesn't carry. Its state
  machine (`ticker_onboarding.process_ticker_requests`):

  ```
  pending --claim--> backfilling --success--> ready
     ^                    |
     |                    +--failure, attempts < 3--> pending (next_attempt_at = +10, +20 min)
     |                    +--failure, 3rd attempt---> failed
     +---- backfilling untouched for over an hour (the run died) ----+
  ```

  `ready` resets `attempts`, `next_attempt_at` and `last_error`. A `failed` row stays failed
  until something moves it back to `pending` (the admin retry, TK-6).

An insert is `ON CONFLICT DO NOTHING`. A user's request or a concurrent sync can add the same
ticker between the sync's read and its write, and the next sync turns that row into an update.
