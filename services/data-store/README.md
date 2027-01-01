# data-store

Fetches ETF holdings from iShares and Vanguard, pulls daily OHLCV price history for the constituent tickers, and
stores both in Postgres — orchestrated by Airflow, explorable via pgAdmin.

This README is the operational guide. For how the service is put together and why, see
[`docs/architecture.md`](docs/architecture.md); for the tables themselves,
[`docs/schema.md`](docs/schema.md). The planned knowledge graph's versioned financial vocabulary,
example graph and data-source audit are in [`ontology/`](ontology/README.md).

## Fund configuration

Which funds get scraped is driven by `config/etfs.yaml`, which is **gitignored, not committed**.
Set yours up by copying the template:

```bash
cp services/data-store/config/etfs.yaml.example services/data-store/config/etfs.yaml
```

then edit it to list the funds you want to track. For an existing deployment, merge the
new entries into its existing `funds` list. The example contains public mappings for three funds:

| Fund key | Provider | ISIN | Listed ticker |
|---|---|---|---|
| `ishares_msci_em_imi` | iShares | IE00BKM4GZ66 | `EMIM.AS` |
| `ishares_msci_world_small_cap` | iShares | IE00BF4RFH31 | `IUSN.DE` |
| `vanguard_ftse_all_world_acc` | Vanguard | IE00BK5BQT80 | `VWCE.DE` |

A Vanguard fund's `url` is its Vanguard UK product page; the port id in it (`9679` for VWCE)
identifies the fund to Vanguard's holdings API.

Use the matching entries in `tracked_tickers.yaml.example` to track the funds' own prices.
Once the database is initialized and the deployment configuration is merged, ingest them with:

```bash
uv run data-store ingest-holdings --fund ishares_msci_em_imi
uv run data-store ingest-holdings --fund ishares_msci_world_small_cap
uv run data-store ingest-holdings --fund vanguard_ftse_all_world_acc
uv run data-store sync-tracked-tickers
```

The existing ticker-onboarding job brings their prices and returns into the ingested universe.
The weekly holdings DAG updates every enabled fund. A Vanguard fund is skipped, and the run says
so, until Vanguard publishes a new month-end snapshot. Look-through uses constituent metadata
and weights independently of constituent price history.

### KG-11 holdings validation

The public exports dated 18 December 2026 were retrieved through the iShares product pages and
BlackRock document API. The following coverage is measured in raw reported percentage points:

| Fund | Lines | Raw total | Equity lines | Resolved equity lines | Resolved equity weight | Unresolved equity weight |
|---|---:|---:|---:|---:|---:|---:|
| EM IMI | 2,864 | 98.42 | 2,816 | 2,638 | 95.45 | 2.43 |
| World Small Cap | 3,593 | 100.42 | 3,561 | 3,554 | 99.80 | 0.03 |

The existing MSCI World fund (`ishares_msci_world`, `IWDA.AS`) also passed a live ingest and
readback against disposable PostgreSQL: 1,284 lines with a raw weight total of 100.06% from the
same report date. Its Canadian ticker `NA` is preserved as a literal symbol and resolves to
`NA.TO`. All three listed ETF tickers were also backfilled for the week of 14 December 2026,
onboarded to `ready`, and used together in a synthetic portfolio look-through against the
stored snapshots in the disposable integration database.

The exports publish weights at two decimal places. Preserve these values, including zero and
negative weights, and expose the raw sum. The portfolio calculator rescales each snapshot as it
already does for other funds. The stored `as_of_date` is the scrape date; ingestion logs the
provider report date separately.

Resolution means the shared mapping produces a Yahoo symbol. Representative symbols on each new
mapped exchange were checked against Yahoo's public ticker search. Availability of historical
prices for individual constituents still depends on the price provider. Unresolved equity weight
in EM IMI includes Abu Dhabi (0.95), Malaysia (1.08), BSE (0.10) and the Philippines (0.30),
whose raw symbols or exchange mappings need additional verification. Remaining unmapped lines on
unlisted or unsupported markets carry zero reported weight in that export. Small Cap's gaps
include a 0.01-point AKT line and a 0.02-point equity line without a ticker. These lines continue
to contribute any available country, sector, currency, name and asset-class metadata to exposure
reads. The API returns null `yfinance_ticker` for each unresolved line.

The EM IMI export also contains two different names with Hong Kong symbol `2268`: the current
WuXi XDC line at 0.02% and a zero-weight Youyuan line. Both source rows are retained; market-data
fetches deduplicate their resolved symbol, and the heavier row takes precedence when matching a
direct stock. This is a limitation of matching listings by symbol and exchange.

A fund's optional `ticker` is its own tradeable ticker (e.g. `IWDA.AS` for
`ishares_msci_world`). It's how portfolio finds the holdings of a fund someone holds, through
`GET /etf-holdings`, so set it for every fund that's held. Two funds can't share one.

### KG-12 Vanguard holdings validation

VWCE's snapshot reported for 30 November 2026 was fetched live on 22 December 2026 through the
holdings source, and mapped and resolved with ingest's own rules:

| Fund | Lines | Raw total | Equity lines | Resolved equity lines | Resolved equity weight | Unresolved equity weight |
|---|---:|---:|---:|---:|---:|---:|
| FTSE All-World (VWCE) | 3,929 | 100.00 | 3,596 | 2,981 | 94.83 | 4.30 |

The rest, 0.87 points, is cash (0.40), a China A-share total-return swap (0.32), index futures
(0.15) and FX forwards. The unresolved equity weight is mostly India (1.81), Sweden (0.70),
Denmark (0.35), Singapore (0.35) and Saudi Arabia (0.32), markets whose Vanguard symbols yfinance
doesn't use, plus lines without a ticker (French loyalty shares, Brookfield). Resolved symbols in
each mapped market were checked against yfinance closes for the report date: divided by
Vanguard's USD price, they give the same FX rate for every line of a market. Against IWDA's
stored snapshot, issuer matching finds the Vanguard issuer for 92.1% of IWDA's equity weight.
Details and the remaining gaps are in [`docs/holdings-providers.md`](docs/holdings-providers.md#vanguard).

### Provider terms

This project provides the tooling only. It is the user's responsibility to review and comply
with each provider's terms for any fund URL they configure here, including any restrictions on
scraping, redistribution or commercial use.

- **iShares**: data scraped from iShares product pages is subject to iShares' own terms and
  conditions.
- **Vanguard**: Vanguard UK's terms of use
  (https://www.vanguard.co.uk/professional/terms-and-conditions, read 22 December 2026) license
  the site "solely for your personal, informational and non-commercial use", and prohibit
  conduct that could overburden it, "including … using devices or software that provide repeated
  automated access to this website". The source keeps its access small for that reason: one
  one-line request to check the report date, a full fetch (about three requests, two seconds
  apart) only when a new monthly snapshot appears, and the fetched data stays in your own
  database.

## Tracked tickers (ETFs, ETCs, commodities, crypto, standalone stocks)

`config/tracked_tickers.yaml` — also gitignored, also optional — lists tickers to price
*directly*, not derived from any fund's holdings: the ETF itself (not its constituents), an
ETC, crypto, or a standalone stock. Set yours up the same way:

```bash
cp services/data-store/config/tracked_tickers.yaml.example services/data-store/config/tracked_tickers.yaml
```

Each entry needs `ticker` (the yfinance symbol, e.g. `IWDA.AS`, `BTC-USD`), `asset_type` (one
of `equity` / `etf` / `commodity` / `crypto` / `etc` / `fund`), `display_name`, `price_source`, and
`enabled`. If the file doesn't exist, `ingest-market-data` just treats it as "no tracked
tickers" — you don't need to create it if you only care about fund-holdings-based pricing.

A ticker that appears both here and in a fund's holdings (e.g. a stock you track directly that
also happens to be a holding) is only fetched once per run, not once per source —
`ingest-market-data` resolves the full ticker list across every fund's holdings and this file
before fetching anything, deduping by ticker. If the same ticker appears in both, the
`tracked_tickers.yaml` entry's `asset_type` wins.

The pricing flows don't read this file directly. Every `ingest-market-data` and
`backfill-market-data` run first syncs it into the `tracked_tickers` table, then reads the table
(see `docs/schema.md`). A newly added ticker is priced daily only once onboarding has backfilled
its history and marked it `ready`. To sync without pricing anything:

```bash
uv run data-store db init               # creates the table, once
uv run data-store sync-tracked-tickers  # adds new YAML tickers, applies YAML edits
```

The YAML is authoritative for every ticker it names. Removing a ticker from the file leaves its
row in place, with a warning; set `enabled: false` instead to stop pricing it.

## Currency configuration

`config/currencies.yaml` lists the currencies tracked for FX conversion rates, fetched from
yfinance — gitignored, same as `etfs.yaml`/`tracked_tickers.yaml`. Set yours up by copying the
template:

```bash
cp services/data-store/config/currencies.yaml.example services/data-store/config/currencies.yaml
```

It names one `base_currency` and lists every currency to track, each with `code` and `enabled`.
Every other *enabled* currency is fetched as a rate against `base_currency` (e.g. base `EUR`,
currency `USD` → yfinance ticker `EURUSD=X`) — cross-rates between two non-base currencies (e.g.
GBP → CHF) aren't fetched or stored directly; derive them by division through the shared base. See
[`docs/schema.md`](docs/schema.md)'s `fx_rates` section for the exact rate convention.

Unlike `tracked_tickers.yaml`, this file is **required** — `ingest-fx-rates`/`backfill-fx-rates`
raise a config error if it's missing, since there's no sensible "not configured yet" state for the
currency list an FX ingest needs to run at all.

## Airflow

Airflow orchestrates ingestion via its DAGs:

- **Scheduled:** `ingest_holdings` (`@weekly`), `daily_pipeline` (`@daily`), `macro_indicators`
  (`@monthly`) and `ticker_onboarding` (every 5 minutes).
- **Unscheduled, manually triggered backfills:** `backfill_market_data` and `backfill_fx_rates`.

`ticker_onboarding` takes each newly added tracked ticker (a new `tracked_tickers.yaml` entry,
or a user's request) through a full-history backfill, its currency's FX rates and its returns,
then marks it `ready` for the daily ingest. It runs `data-store process-ticker-requests`, which
you can also run by hand. A failure is retried after 10, then 20 minutes. Only a ticker given up
on after the 3rd attempt turns the run red.

`daily_pipeline` runs five flows: `ingest-market-data`, `ingest-regimes`, `ingest-fx-rates` and
`ingest-risk-free-rates` start together with no dependency between any pair of them — a
hand-curated regimes CSV, a currency-conversion rate, an overnight interest rate, and a security's
price have nothing to do with each other — and
`calculate-returns` runs afterward if `ingest-market-data` saved any prices, since it rebuilds
`market_returns` from whatever `ingest-market-data` just landed. A partial ingest still fails the
run, but it doesn't hold back the returns of the tickers it did save. If nothing was saved, the
rebuild is skipped. It does not wait on the regimes, FX or risk-free branches, which write to
unrelated tables.
`ingest-market-data`/`backfill_market_data` fetch prices, dividends and stock splits together in
one pass — a single `Ticker.history()` call already returns all three, so there's no separate
price/dividend DAG pair to keep in sync.

Each DAG calls the same `data_store` job the CLI calls, through `@task.external_python`. That
runs the job in this project's own interpreter — which it must, since the workspace needs Python
3.14 and the Airflow image ships 3.13 — while keeping Airflow's environment free of this
project's heavy dependencies. Crucially it also hands the job's **return value** back to Airflow
as an XCom, so each DAG ends with a `check_run` task that fails the run on a partial failure, or
on a "successful" run that saved nothing. A task reports what happened, not just that a command
exited zero.

What counts as a failure differs by flow, deliberately:

- **A `tickers` value that matches nothing fails.** The run didn't do what it was asked, so it
  goes red rather than quietly green.
- **`ingest_market_data` fails on zero rows.** Its window spans several days, and `rows_saved`
  counts rows in `raw_market_data` — present for every trading day regardless of whether any
  ticker paid a dividend or split that day — so zero means something is wrong even when no
  individual step reported an error. Dividends/splits being sparse (most days, no followed
  ticker has either) doesn't change this: those are columns on a row that's there anyway, not a
  separate save that could legitimately produce nothing.
- **`ingest_market_data` and `ingest_fx_rates` also fail when any ticker or currency pair was
  missed**, meaning Yahoo didn't answer for it (`..._unreachable`) or something unexpected went
  wrong (`..._errored`). Everything else is still saved, and returns are still rebuilt for it. A
  warning names what was missed, and the next run fetches it from its last stored day. A ticker
  Yahoo has no prices for (`tickers_no_data`) isn't a failure. When Yahoo rate-limits the run, it
  pauses and continues, for up to 15 minutes in total.
- **`ingest_regimes` also fails on zero rows saved, but only when the CSV had entries to save.**
  An empty `regimes.csv` is reported as `nothing_to_do`, not a false alarm; a non-empty CSV that
  silently wrote nothing is exactly the anomaly this check exists to catch.
- **`backfill_market_data` does not.** Once every ticker is already covered, a rerun correctly
  saves nothing — that's success, not a stall.
- **`ingest_fx_rates` fails on zero rows for the same reason `ingest_market_data` does.**
  `config/currencies.yaml` always has at least the base currency plus whatever else is enabled, so
  an "ok" run saving nothing means something upstream (e.g. every currency pair's fetch failing)
  went wrong.
- **`backfill_fx_rates` does not**, for the same reason `backfill_market_data` doesn't — a rerun
  once every pair is covered correctly saves nothing.
- **`ingest_risk_free_rates` fails on zero rows.** Its 7-day window always spans published €STR
  days, and the upsert counts a refetched day as written, so zero means the fetch came back empty
  when it shouldn't have.

Airflow runs on a **custom image** (`Dockerfile.airflow`: the official `apache/airflow` image +
`uv` + this workspace, baked in at build time, browser included). Bring it up with Docker
Compose — the image builds automatically on first run:

```bash
cd services/data-store
docker compose up -d
```

`dags/` and `config/` are bind-mounted, so DAG edits and configuration changes (a new fund, a
new exchange suffix) take effect on the next run with no rebuild. **Application code under
`src/data_store/` is baked into the image**, so after changing it, rebuild explicitly:

```bash
docker compose build
docker compose up -d --force-recreate airflow-apiserver airflow-scheduler airflow-dag-processor airflow-triggerer
```

Once the stack is healthy, the UI is at [http://localhost:8081](http://localhost:8081) (port
configurable via `AIRFLOW_PORT` in `.env`).

Log in with the admin credentials set in `services/data-store/.env`
(`AIRFLOW_ADMIN_USERNAME` / `AIRFLOW_ADMIN_PASSWORD`, copied from `.env.example` — see that file
for how to generate them). No credentials are stored in this README; check your local `.env`.

`airflow-init` chowns the bind-mounted `dags/`/`logs/` dirs to `AIRFLOW_UID` on every start. Set
`AIRFLOW_UID` in `.env` to your host UID (`id -u`) so those directories stay writable by you — if
you forget and they end up owned by the container's default uid, reclaim them with:

```bash
sudo chown -R $(id -u):$(id -g) services/data-store/dags services/data-store/logs
```

## Database + pgAdmin

Postgres and pgAdmin are also brought up by the same Docker Compose stack:

```bash
cd services/data-store
docker compose up -d postgres pgadmin
uv run data-store db init  # applies src/data_store/db/schema.sql
```

pgAdmin is at [http://localhost:5050](http://localhost:5050) (port configurable via
`PGADMIN_PORT`). Log in with `PGADMIN_DEFAULT_EMAIL` / `PGADMIN_DEFAULT_PASSWORD` from `.env`.

On first run, the bind-mounted `.data/pgadmin` directory may end up owned by `root` (Docker
creates it before pgAdmin's container user can claim it), which makes pgAdmin's container
crash-loop with a `Permission denied: '/var/lib/pgadmin/sessions'` error. If that happens:

```bash
sudo chown -R 5050:5050 services/data-store/.data/pgadmin
docker compose restart pgadmin
```

To explore the data, register a server in pgAdmin:

1. Right-click **Servers** → **Register** → **Server...**
2. **General** tab: any name, e.g. `data-store`
3. **Connection** tab:
   - **Host name/address**: `postgres` — the Compose service name, not `localhost`, since pgAdmin
     reaches Postgres over the Compose network, not your host
   - **Port**: `5432` — the container's internal port, not the host-side `POSTGRES_PORT`
   - **Maintenance database** / **Username** / **Password**: your `POSTGRES_DB` /
     `POSTGRES_USER` / `POSTGRES_PASSWORD` values from `.env`

`etf_holdings` and `raw_market_data` then show up under
`data-store → Databases → <your db> → Schemas → public → Tables`.

## Knowledge graph (Neo4j)

Set `DATA_STORE_GRAPH_PASSWORD` in `.env` (at least 8 characters) before running any Compose
command here; Compose stops without it. The stack then starts Neo4j and creates the graph's
constraints and indexes. To run that step by hand, also set `DATA_STORE_GRAPH_URI`:

```bash
uv run data-store graph init
```

It is safe to repeat. Neo4j Browser is at <http://localhost:7474>, on this machine only: log in as
`neo4j` with that password. The graph has no data yet. To change the password or rebuild the
graph, see [`docs/deployment.md`](docs/deployment.md#neo4j).

## Running ingestion via the CLI

With Postgres up and the schema applied, and `config/etfs.yaml` set up (see above), run the
ingestion flows end to end:

```bash
cd services/data-store
docker compose up -d postgres pgadmin
uv run data-store db init
uv run data-store ingest-holdings              # fetches each fund's holdings, loads etf_holdings
uv run data-store ingest-market-data --days 7  # reads tickers from etf_holdings, loads raw_market_data
uv run data-store calculate-returns            # rebuilds market_returns from raw_market_data
```

`ingest-market-data` (and its `backfill-market-data` counterpart) fetch prices, dividends and
stock splits together — one `Ticker.history()` call per ticker returns all three, so there's no
separate command to run for dividends. They accept `--fund KEY` (only that fund's holdings —
tracked tickers from `tracked_tickers.yaml` are always included regardless), `--days N` (default
7, ingest only) for the lookback window — a ticker whose latest stored close is older than that
is caught up from it, up to a year back, so a run after an outage fills the gap — and
`--ticker TICKER` (repeatable) to restrict the run to
specific final, post-suffix-resolution tickers (e.g. `--ticker AAPL --ticker 0700.HK`) — matches
any currently followed ticker, fund-holdings-derived or tracked; useful for a small manual run or
re-attempting specific tickers that previously failed. Omit it to run against everything
followed, as before. A `--ticker` value matching nothing is logged as a warning naming it, so a
typo doesn't quietly look like a successful run that had nothing to do.

### Fetching missed tickers again

When a run says tickers were missed, the next daily run fetches them. To do it sooner, wait a few
minutes if Yahoo was rate-limiting, then name them:

```bash
uv run data-store ingest-market-data --ticker AAPL --ticker 0700.HK
uv run data-store calculate-returns --ticker AAPL --ticker 0700.HK
uv run data-store ingest-fx-rates --currency USD   # a missed currency pair, by quote currency
```

### Rerunning a backfill

Run `backfill-market-data` with no `--earliest-date` and it resumes: every ticker that already
has stored data is skipped, and only tickers with none are fetched (as far back as the source
goes). That's what makes a rerun after an interruption cheap — a source returns a ticker's whole
requested range in one call, so each ticker is either fully fetched or untouched, never
half-done, and "has rows" really does mean "finished".

Pass `--earliest-date YYYY-MM-DD` only to reach *further back than a previous run did*: it
fetches each ticker the stretch between that date and its earliest stored date. That mode
re-requests every ticker, so it's the slow path — expect the full multi-hour walk.

### Repairing a ticker after a split

Yahoo restates a ticker's whole price and dividend history into the new scale when it splits, so
the daily ingest re-fetches that ticker's full history when it first sees the split, and saves it
in one go. If that fails, nothing is saved for the ticker: it stays at its last good prices, the run
is partial, and a warning names it. Every later run retries. To retry sooner:

```bash
uv run data-store ingest-market-data --ticker AAPL
uv run data-store calculate-returns --ticker AAPL
```

**If the warning says the restated history has no usable row for a stored date, retrying won't help**
until Yahoo corrects that date. Don't use `--force-refresh` here: it only adds and overwrites rows, so
the old-scale rows would stay beside the new ones. Check the dates the warning names and decide
what to do with those rows first.

`--force-refresh` is for a history that is already stored on two scales:

```bash
uv run data-store backfill-market-data --ticker AAPL --force-refresh
```

It rewrites the ticker's whole stored range instead of only extending below its earliest stored
date, which neither of the modes above can do. Pair it with `--ticker`; without one it re-requests
every followed ticker's full history.

### Calculating returns

`calculate-returns` rebuilds `market_returns` — split-adjusted price and price/dividend/simple/log
returns — from whatever is currently in `raw_market_data`. Run it after
`ingest-market-data`/`backfill-market-data` land new data:

```bash
uv run data-store calculate-returns                # every ticker with stored market data
uv run data-store calculate-returns --ticker AAPL   # just this ticker (repeatable)
```

Unlike the other flows it reads no config and does no ticker resolution — it discovers sources and
tickers directly from `raw_market_data`. It's also always a **full rebuild** of whatever tickers
it's asked about, never an incremental append: a split changes the correct value of every earlier
row for that ticker, so recomputing everything is what keeps the table correct after one, not just
faster to run. See `docs/schema.md`'s `market_returns` section for the formulas and why there is
no split term in them.

### Loading FX rates

`ingest-fx-rates` fetches daily currency-conversion rates for every enabled currency in
`config/currencies.yaml`, plus the currency of every enabled tracked ticker (so a newly added
ticker in, say, ZAR needs no YAML edit), against its `base_currency`. A currency the YAML marks
`enabled: false` stays off, with a warning:

```bash
uv run data-store ingest-fx-rates --days 7   # rolling window, same default as ingest-market-data
```

It accepts `--days N` (default 7; a pair behind that window catches up the same way as
`ingest-market-data`'s tickers) and `--currency CODE` (repeatable) to restrict the run to
specific quote currencies, e.g. `--currency USD --currency GBP`. A `--currency` value matching
nothing configured is logged as a warning naming it, same convention as `--ticker`.

`backfill-fx-rates` fills full historical rates, one currency pair at a time with a deliberate
delay between fetches — the same resume/`--earliest-date`/`--force-refresh` semantics as
`backfill-market-data`:

```bash
uv run data-store backfill-fx-rates                       # resume: fetch whatever's missing
uv run data-store backfill-fx-rates --currency USD         # just the EUR/USD pair (or your base's)
uv run data-store backfill-fx-rates --earliest-date 2010-01-01   # reach further back than before
```

### Loading risk-free rates

`ingest-risk-free-rates` fetches the ECB's euro overnight rates, €STR (from 2019-10-01) and
EONIA (1999-01-04 to 2021-12-31, now discontinued), from the ECB Data Portal into
`risk_free_rates`. It needs no config and no API key:

```bash
uv run data-store ingest-risk-free-rates            # rolling 7-day window
uv run data-store ingest-risk-free-rates --days 30
```

There is no separate backfill command. A series with nothing stored is fetched over its whole
history, so the first run is the backfill (about 7,700 rows in two requests). After that, €STR is
refetched over the window, and EONIA, already stored and closed, is skipped with a log line. See
`docs/schema.md`'s `risk_free_rates` section for the units and the series keys.

### Loading market regimes (optional)

`config/regimes.csv` — also gitignored, like `etfs.yaml` — is a hand-curated reference list of
historical market and economic regimes (recessions, bear markets, monetary policy cycles, commodity
shocks, geopolitical events), annotated with their scope, dimension, date range, severity and source
citation. Use it to categorize backtests (e.g. "what was the drawdown during the GFC?") and
correlate portfolio behaviour with external conditions.

This file is **optional** — if you don't create it, `ingest-regimes` succeeds and leaves the table
empty. To use it, copy the template and edit:

```bash
cp services/data-store/config/regimes.csv.example services/data-store/config/regimes.csv
```

then edit it to add or modify regime entries — see `regimes.csv.example` for the column definitions
and some sample events. Load it into the database:

```bash
uv run data-store ingest-regimes
```

Each `ingest-regimes` run replaces the entire `regimes` table from the CSV file — full sync, not
upsert. Because the source is hand-curated and changes infrequently, there is no scheduled Airflow
DAG; run it manually after editing the CSV.

### Loading macro indicators (inflation, growth and labour)

Both macro jobs require `config/macro_series.yaml` (gitignored). For a new installation, copy the example and edit the
series you want to track. Override the location with `DATA_STORE_MACRO_SERIES_PATH`.

```bash
cp services/data-store/config/macro_series.yaml.example services/data-store/config/macro_series.yaml
uv run data-store ingest-macro-indicators
uv run data-store calculate-macro-indicator-rates
```

**Existing installations** can merge the eight daily entries from the example into their
catalogue under `series`, preserving custom entries. Run the two CLI jobs above to load history.
The CLI ingests every enabled frequency. Airflow schedules daily entries in `daily_pipeline`
and monthly and quarterly entries in `macro_indicators`. Both rebuild all stored rates.

| Region | Source | Daily indicator codes |
| --- | --- | --- |
| EA | ECB | Deposit facility rate `DFR`, AAA government spot yields `AAA_2Y` and `AAA_10Y` |
| US | FRED | Effective federal funds rate `DFF`, Treasury yields `DGS2` and `DGS10`, five-year breakeven `T5YIE` and five-year forward inflation expectation starting in five years `T5YIFR` |

The example includes US headline and core CPI, core PCE, real GDP, industrial production,
unemployment and payrolls from FRED. From Eurostat it adds euro-area headline and core HICP,
GDP growth, industrial production, unemployment and the Economic Sentiment Indicator (a free
stand-in for PMIs, which are proprietary).
Ingestion requires `FRED_API_KEY` when enabled FRED entries are present (see `.env.example` and
<https://fred.stlouisfed.org/docs/api/api_key.html>). Calculation uses the catalogue and stored
raw observations, so it needs no provider credentials.

Each entry specifies a provider (`source`), its `source_code`, the stable `indicator_code` used
in the database, `region`, `indicator_type`, `frequency`, `unit`, `measure` and
`calculation_method`. An optional boolean `enabled` defaults to `true`. Eurostat entries also
specify `filters` with a single value for each dimension. The loader requires `filters.geo`
to match `region`, with `EA` mapped to `EA21` (a disabled entry may keep `EA20`). A separate indicator code allows multiple
measures from one dataset to coexist. Daily series use source-reported values.

**Migrating from `macro_regions.yaml`.** Copy the new example before upgrading macro jobs. For
each additional enabled Eurostat region in the old file, duplicate the enabled Eurostat entries
and change their `region` and `filters.geo`. For example, set both to `DE` for Germany, or `EL` for
Greece. The euro-area aggregate uses our stable region code `EA` with provider geo code `EA21`.
For US-only ingestion, set `enabled: false` on Eurostat and ECB entries. Keep the entries so
calculation continues to apply their treatments to stored observations and the API can still
serve their historical rates. Removing the last declaration of a stored source and indicator
code makes the next rate rebuild skip that series and report a partial result. Ingestion also
reports a partial result if an enabled series has no observations saved during the run.

**Treat stored series identities as permanent.** When changing an existing series' `source_code`
or provider filters, assign a new `indicator_code`. Keep the old entry with `enabled: false` if
you want to retain its history. Reusing the old code for a different series would mix its new
observations with older dates from the original definition, because raw ingests upsert by
series identity and date.

`raw_macro_indicators` stores the provider observations verbatim with a unit describing each
value. `macro_indicator_rates` stores one derived series per
`(source, indicator_code, region)`. Price indices, output and payroll levels become YoY
percentages, while daily rates, unemployment and Eurostat's already-reported rates and sentiment index pass
through.
See [schema](docs/schema.md) for calculation details. Raw upserts and transactional rate rebuilds
make both commands safe to rerun.

### Holdings ingest and market data ingest are independent

`ingest-market-data` always reads the
*current* ticker list from `etf_holdings` (whatever `ingest-holdings` most recently loaded), not
a fresh scrape, so it can run on its own daily cadence without depending on a holdings scrape
having just run.

Non-equity holdings (futures, cash, FX lines) are excluded automatically. Non-US-listed equities
need a yfinance exchange-suffix ticker mapping (e.g. `0700` on the Hong Kong exchange -> `0700.HK`)
— resolved via `config/yfinance_exchange_suffixes.yaml`, a **committed** file (unlike
`etfs.yaml`/`tracked_tickers.yaml`, since it's generic reference data, not personal fund choices).
A holding on an exchange with no entry there is logged as a warning naming the ticker and the raw
exchange string, and skipped for that run — `ingest-market-data`/`backfill-market-data` never
send a bare or guessed ticker to yfinance, which would otherwise silently return zero rows instead
of erroring. If you add a fund with holdings on an exchange not yet in that file, add an entry for
it (query `SELECT DISTINCT exchange FROM etf_holdings` for the exact raw string — don't guess
spelling).

yfinance's per-market ticker syntax also doesn't always match the raw symbol iShares scrapes, even
once the right suffix is appended — e.g. Hong Kong codes need zero-padding (`"1"` → `"0001.HK"`),
Nordic/Canadian share classes use a hyphen where the raw ticker has a space or dot
(`"VOLV B"` → `"VOLV-B.ST"`). These are handled automatically by exchange (see
`pipeline._TICKER_NORMALIZERS`). For one-off cases no general rule covers — the source's exchange
tagging is simply wrong, or a ticker needs a full rewrite (e.g. `"BRKB"` → `"BRK-B"`) — add an
entry to the same file's optional `ticker_overrides:` section; verify it against real yfinance
data before adding it.

## Running the read API

A FastAPI app over the tables this service owns, for other services (`portfolio`, `web`) to
consume. It is mostly read-only: the tracked-ticker routes, which queue and manage tickers for
onboarding, are the exception. See
[`docs/read-api.md`](docs/read-api.md) for the design. Requires `INTERNAL_API_SECRET` (see
`.env.example`); the app refuses to start without one.

```bash
uv run uvicorn data_store.api.app:create_app --factory --host 0.0.0.0 --port 8000
```

Or as part of the compose stack (`docker compose up -d api`), reachable at
`http://localhost:${DATA_STORE_API_PORT:-8082}`. Every route but `/health` requires
`Authorization: Bearer <INTERNAL_API_SECRET>`. There is no `/docs`, `/redoc` or `/openapi.json`
— those can't be served behind the bearer, so the endpoint list below is the contract; see
[`docs/read-api.md`](docs/read-api.md) for why.

| Endpoint | Returns |
|---|---|
| `GET /health` | Liveness, unauthenticated |
| `GET /prices/{ticker}?start=&end=&source=yfinance` | `market_returns` series: split-adjusted close, future split factor, the four return columns |
| `GET /fx/{base}/{quote}?start=&end=&source=yfinance` | FX rate series for any pair of enabled currencies — direct, inverse, or triangulated through `config/currencies.yaml`'s `base_currency` as needed |
| `GET /macro/series` | Every macro series with stored rates: source, code, region, category, measure, frequency, unit, first and last dates |
| `GET /macro/series/{source}/{code}?region=&start=&end=` | One macro series' observations, with the same description |
| `GET /etf-holdings` | Every fund in `config/etfs.yaml`, with its tradeable `ticker` and newest snapshot date |
| `GET /etf-holdings/{fund_key}/latest` | Every line of the fund's newest holdings snapshot, with each equity line's resolved yfinance ticker |
| `GET /tickers?source=yfinance` | Every ingested ticker, sorted and unpaginated |
| `GET /tickers/{ticker}?source=yfinance` | Existence/validity: whether the ticker is ingested, whether returns have been computed for it, and its onboarding `status` if it's tracked |
| `GET /tickers/{ticker}/lookup?source=yfinance` | What adding the ticker would do: already `tracked` (with its status), `available`, `unsupported`, `not_found`, or `unavailable` |
| `POST /tracked-tickers` | Add a ticker for onboarding. Body: `{ticker, requested_by, enforce_limit, source}`. 201 added / 200 already tracked; 404, 422, 429 (daily limit), 503 |
| `GET /tracked-tickers?requested_by=&status=&ticker=` | Tracked tickers with their onboarding status |
| `PATCH /tracked-tickers/{ticker}` | `{enabled}` or `{retry: true}` for a failed ticker; 409 for a YAML-managed ticker's `enabled` |

```bash
curl -H "Authorization: Bearer $INTERNAL_API_SECRET" \
     "localhost:8082/prices/IWDA.AS?start=2024-01-01&end=2024-01-31"
```

## Running ingestion via Airflow

With the full stack up (`docker compose up -d`) and `config/etfs.yaml` set up, the scheduled DAGs
run on their own schedule once unpaused in the UI. To trigger any of them manually — from the
UI's "Trigger DAG" button, or from a shell:

```bash
docker exec <airflow-scheduler-container> airflow dags trigger ingest_holdings
docker exec <airflow-scheduler-container> airflow dags trigger daily_pipeline
docker exec <airflow-scheduler-container> airflow dags trigger backfill_market_data
docker exec <airflow-scheduler-container> airflow dags trigger backfill_fx_rates
docker exec <airflow-scheduler-container> airflow dags trigger macro_indicators
docker exec <airflow-scheduler-container> airflow dags trigger ticker_onboarding
```

Task logs land under `services/data-store/logs/dag_id=.../run_id=.../task_id=.../attempt=N.log`
(bind-mounted, so readable from the host — no need to shell into the container).

`daily_pipeline`/`backfill_market_data` both accept a `tickers` param (a JSON array, default `[]`)
via the UI's "Trigger DAG w/ config" dialog, passed to the job as an ordinary `list[str]`. Leave it
empty to run against everything followed. On `daily_pipeline` this restricts both the
market-data-ingest and returns-calculation tasks together (it has no effect on regimes ingest or
FX rate ingest, neither of which has a ticker concept). `backfill_fx_rates` accepts its own
`currencies` param (also a JSON array, default `[]`) restricting the run to specific quote
currency codes, e.g. `["USD", "GBP"]`.

There is no shell in the path any more, so the value is never interpolated into a command line
and the escaping the old `BashOperator` needed is simply gone.

Each run's counts are visible in the UI under the task's XCom (`return_value`) — rows saved,
tickers resolved, groups or tickers failed — and are what `check_run` decides on.

## Tests

Unit tests need nothing running and are what a plain `pytest` gives you:

```bash
uv run pytest services/data-store
```

The integration suite is separate, and is the only coverage of the parts a fake can't
reach — `COPY`-into-temp-table upserts, `ON CONFLICT` behaviour, and whether `schema.sql`'s
migrations stay idempotent across reruns. It's marked `integration` and deselected by default
(root `pyproject.toml`), so it only runs when asked for:

```bash
docker compose -f docker-compose.test.yml up -d --wait   # from the repo root
uv run pytest services -m integration
```

They run against the disposable `data_store_test` database from the repo root's
`docker-compose.test.yml`, never this service's own `postgres` container. The tests delete rows
(all of `regimes`, plus test tickers in `raw_market_data` and `market_returns`), and the root
`conftest.py` refuses to start an integration run against any other database. They apply the
schema themselves, so the empty test database needs no seeding step. The graph tests wipe Neo4j,
and use the same file's `data-store-neo4j-test`. CI starts the same compose
file, so they can't quietly rot into "passes on the machine of whoever started the database".
