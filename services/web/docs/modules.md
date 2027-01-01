# web modules

What each module in `services/web/src/web` is for. Split out of
[`architecture.md`](architecture.md) for size before PD-25, verbatim apart from this header and
the entries PD-25 added. It is part of the same document, so `.claude/rules/architecture.md`
applies to it: a change that adds, removes or moves a module updates this file in the same
change.

- `settings.py` — `WEB_AUTH_API_URL`, `WEB_INTERNAL_SECRET`, `WEB_PORTFOLIO_API_URL`,
  `WEB_PORTFOLIO_INTERNAL_SECRET`, `WEB_BRAND_DIR`, `WEB_COOKIE_SECURE`,
  `WEB_API_HOST`/`WEB_API_PORT`, `WEB_HTTP_TIMEOUT_SECONDS`, and agent's three (PD-25):
  `WEB_AGENT_API_URL` and `WEB_AGENT_INTERNAL_SECRET`, both optional (either unset and Pedro is
  unavailable, every page unaffected), and `WEB_AGENT_STREAM_TIMEOUT_SECONDS` (default 150), the
  read timeout on an answer's stream, refused at or under agent's 120s turn so a long answer
  ends with agent's own event rather than web's timeout. MC-3 adds `WEB_DATA_STORE_API_URL` and
  `WEB_DATA_STORE_INTERNAL_SECRET`, optional in the same way (either unset and `/macro` says its
  data isn't set up). Its own
  `SettingsError`, but the typed env readers (`int_env`/`float_env`/`bool_env`, including the
  set-but-empty-falls-back-to-default handling that keeps an interpolated-empty compose variable
  from silently stripping `Secure`) come from `shared.env` — the same functions `auth/settings.py`
  uses, extracted there after both carried a byte-for-byte copy.
- `auth_client/{base,http_client,errors}.py` — the `AuthClient` Protocol, its real
  implementation, and one error hierarchy (`AuthClientError`) routes catch with a single `except`.
  `delegate_token` (PD-25) asks auth's `POST /tokens/delegate` for the short-lived bearer token
  web hands agent, forwarding the browser's Cookie as `validate_session` does. It's asked for per
  chat request and never stored: it lives five minutes, and the session cookie stays the only
  long-lived credential.
- `agent_client/{base,errors,sse,http_client,unconfigured}.py` (PD-25) — the `AgentClient`
  Protocol over agent's chat API and the typed events web renders, in the same split as the other
  clients. `http_client.py` sends `X-Internal-Secret`, the delegated token as a bearer and an empty
  Cookie on every call, and gives the answer's stream its own read timeout. A conversation id that
  isn't a UUID is `ConversationNotFound` without a call (agent's path types it as one, and a
  dot segment could reach another endpoint with the user's token); a valid one is sent in its
  canonical form. The stream stops reading at its terminal event, so a connection dropped after
  it leaves the answer complete. `sse.py` reads agent's
  frames into events: an unknown type (stage 2's `action_proposed`, or one a later agent adds) is
  skipped, an unreadable frame or a stream that ends without a terminal event is
  `StreamInterrupted`, which the panel shows as an incomplete answer. The errors split by what the
  user sees: `AgentUnavailable` before anything began, `RunActive` (another tab is answering),
  `ConversationNotFound`, `StreamInterrupted`. `unconfigured.py` is the client `create_app` uses
  when either agent setting is unset: it reports Pedro unavailable on every call, so a deployment
  without agent needs nothing else. agent gets its own `httpx.AsyncClient`, so a long-lived
  stream never holds a connection in the pools the pages use. PD-26 added `get_consent` and
  `set_consent`, and `AgentNotConfigured`, which `unconfigured.py` raises; `configured` says the same without a call.
- `api/settings_page.py` (PD-26) — `/settings/pedro` and its AI-processing section ([`architecture.md`](architecture.md),
  "Consent screen").
- `pedro_markdown.py` (PD-25) — pure: `render_markdown`, Pedro's text as safe HTML
  ([`chat-ui.md`](chat-ui.md), "Rendering Pedro's text"). markdown-it-py's CommonMark with raw
  HTML off and tables on. A core rule drops the href of every link not on this site (through
  `theme.safe_next`, the redirect check) and turns every image into its alt text; every link is
  parsed first, whatever its scheme, so a refused one shows as its text rather than as raw
  markdown. Render rules make headings bold paragraphs, give tables `.positions-table`, and wrap
  figures (a signed, decimal, currency or percent number, or an ISO date; never a bare count) and
  the user's own tickers in `.mono`.
- `pedro_context.py` (PD-25) — pure: `page_context`, agent's page context for the page a message
  is sent from: its route, an allow-list of query parameters per route (the ones that page reads
  to choose what it shows), its account filter, and the edited mix Labs backtests, checked with
  Labs' own `check_mix` against the tracked tickers its caller passes in. Anything not a path on
  this site, or a path longer than agent's 512 characters, sends no context.
- `pedro_view.py` (PD-25) — pure: how a run ended (`Ending`), read from agent's record of a turn
  (`ending_from_turn`) or from the live stream's terminal event (`ending_from_event`), so a
  reloaded conversation shows what the live one did; the tool-status labels; and the fixed
  per-route suggestions.
- `pedro_stream.py` (PD-25) — pure: `answer_events`, agent's events to the panel's SSE fragments
  (`answer`, `status`, `done`, `announce`) through a `Fragments` port, with the 150ms flush
  throttle and an injectable clock; `encode`, one SSE frame.
- `api/pedro.py` (PD-25) — Pedro's routes: `GET /pedro`, `GET /pedro/panel`,
  `POST /pedro/messages` and `POST /pedro/conversations` ([`endpoints.md`](endpoints.md)). It
  asks auth for a delegated token per request, and its `_Fragments` renders pedro_stream's
  fragments from the same macros the panel renders history with
  (`templates/partials/_pedro.html`). Every auth or agent failure becomes a notice in the panel.
  Its own router, like the other page groups.
- `datastore_client/{base,errors,http_client,unconfigured}.py` (MC-3) — the `DataStoreClient`
  Protocol over data-store's read API, in the same split as the other clients:
  `get_macro_series` and the `MacroSeries`/`MacroPoint` dataclasses. `http_client.py` sends
  `Authorization: Bearer`, data-store's scheme, and maps a 404 to `MacroSeriesNotFound` and
  anything else to `DataStoreUnavailable`. `unconfigured.py` raises `DataStoreNotConfigured`.
  Only for reference data that belongs to no user (see "Key decisions" in
  [`architecture.md`](architecture.md)).
- `api/macro.py` and `macro_view.py` (MC-3, tiles MC-7) — `GET /macro`, on its own router. It
  fetches the eight series concurrently, logs each one's outcome and a summary, and hands what each call
  returned (a series or its error) to `macro_view.build_macro_page`. That pure function builds
  each chart's data island (the union of period starts, one value list per region, the 2% target
  on inflation), the latest figure per region and a note for each region left off, and the
  snapshot tiles. See [`macro-ui.md`](macro-ui.md).
- `macro_trend.py` (MC-7) — pure: a macro series' change over some months, matched by date, and
  the word for it ("rising", "easing", "steady"). Apart from `macro_view.py` because the rule
  isn't tied to the tiles.
- `portfolio_client/{base,http_client,errors}.py` (task 11, extended tasks 12 and 17) — the
  `PortfolioClient` Protocol, its real implementation, and one error hierarchy
  (`PortfolioClientError`). The Labs and risk response parsers moved verbatim to
  `risk_parsing.py`, and the JSON primitives they share to `parsing.py`, when `http_client.py`
  neared 64 KB (RK-29): a split by subject, as portfolio's `risk_jobs.py`; see "Key decisions" for how and why it departs from `auth_client`'s
  shape in a couple of places. Task 12 added `list_positions`/`list_returns` (plus `Position`/
  `Return` dataclasses) to the same trio rather than inventing new files — no new error types were
  needed, since `AccountNotFound`/`PortfolioUnavailable` already cover every failure mode these
  two reads can produce. Task 17 added the ticker-mapping calls (`TickerMapping`,
  `UnmappedInstrument`, `TickerMappingWriteResult`) and one error, `TickerMappingNotFound`: a 404
  from the mapping delete means the mapping is gone, not an account, so it can't reuse
  `AccountNotFound`. UI-6 added `list_latest_returns` (`GET /returns/latest`), parsed into the
  same `Return` dataclass, since `portfolio` serves it with the same response model. UI-7 added
  `positions_rebuild`/`returns_rebuild` to `TransactionWriteResult`. They are `None` when an
  older response lacks them, so a version skew degrades the banner rather than failing the
  write. UI-7 also added `list_unmapped_instruments` (the per-user `GET /instruments/unmapped`),
  which reuses `UnmappedInstrument` and requires its account label (TA-5). UI-14 changed `list_brokers` to return `Broker`
  dataclasses (a key plus its import kinds) and added `import_cashflow`, which shares
  `import_transactions`' multipart upload helper. Unlike UI-7's optional fields, a `/brokers`
  response in the old bare-string shape is raised as `PortfolioUnavailable` rather than
  degraded. Guessing "no imports" would tell the visitor their broker has no importer when it
  may have several. UI-8 added `list_transactions` (`GET /transactions`) and its
  `Transaction` dataclass, mirroring `portfolio`'s `TransactionResponse`. It returns
  `portfolio`'s order unchanged. TA-3 gave it optional filter, order and paging arguments,
  each sent only when set, so a bare call is the same request as before. The transaction delete added
  `delete_transaction` (`DELETE /transactions`), its `TransactionDeleteResult` (the rebuild
  statuses as on `TransactionWriteResult`), and `TransactionNotFound`. `portfolio` 404s an account
  that doesn't resolve and a reference that isn't in it alike, and either way there is nothing of
  the visitor's to delete, so the client maps every 404 on this call to that one error rather than
  guessing from the message. The account delete added `delete_account` (`DELETE /accounts`) and
  its `AccountDeleteResult`; its 404 is the existing `AccountNotFound`. TA-2 added
  `rename_account` (`PATCH /accounts`) and its `AccountRenameResult`; its 404, 409 and 422 are
  the existing `AccountNotFound`, `AccountLabelConflict` and `InvalidPortfolioRequest`. (A `list_growth` call for
  `GET /returns/growth` existed until growth since inception was removed.) PF-3 added `list_holdings` (`GET /holdings`) and its
  `Holdings`/`Holding`/`HoldingAccount`/`HoldingsTotals`, which mirror PF-1's response field for
  field. The summing across accounts is `portfolio`'s, so the combined page makes one call
  rather than one per account. `priced` and `mixed_currency` must be real JSON booleans or the
  response is `PortfolioUnavailable`: a string `"false"` is truthy, and misreading `priced`
  would show a partial sum as the holding's value. No new error type was needed, since
  `/holdings` has no 404 (a user with no accounts gets an empty result). PF-6 added
  `list_portfolio_returns` (`GET /returns/portfolio`, the full series: the chart's ranges crop
  on the client) and its `PortfolioReturns`/`PortfolioSeriesPoint`; no 404
  either. LB-5 added `backtest` (`POST /labs/backtest`, read-only despite the POST) and its
  `Backtest`/`BacktestRow`/`BacktestPeriodReturn`/`BacktestGrowth`/`BacktestAssetStatus`, plus
  `BACKTEST_PERIODS` for the column order, since web can't import portfolio's `Period`. A 422 is
  `InvalidPortfolioRequest`. Every other status, a 404 included, is `PortfolioUnavailable`: the
  route has no account, so `_raise_for_status`'s 404-means-`AccountNotFound` would mislead. An
  asset portfolio can't backtest is a status in the result, never an error. Three checks go
  beyond typing, so that a broken contract can't render as wrong figures: every row must have all
  seven periods, every growth line one value per date, and every period and the growth must carry
  `left_out` (LB-10), since reading a missing one as "nothing left out" would pass the mix's
  figure off as every asset's. A value can be null: a Max line before its
  asset's first day (LB-9). The shared 10 s timeout fits: the flow took
  about 2.2 s for 50 assets over Max against the dev data. RK-12 added `ex_post_risk`
  (`GET /risk/ex-post`) and its `ExPostRisk`/`ExPostWindow`/`ExcludedHolding`, reusing RK-9's
  `RiskFigure`, `RISK_FIGURE_KEYS` and figure parser; `RISK_WINDOWS` names the standard windows
  both tables use (`BACKTEST_RISK_WINDOWS` is the same tuple). As for `backtest`, every non-200
  is `PortfolioUnavailable`. Beyond typing, every window must carry all twelve figures, none of
  them null (an uncovered ex-post window greys each figure, unlike a backtest window), and the
  windows must be exactly `RISK_WINDOWS` in order, so a figure can't land under the wrong
  heading. An empty `windows` list is the "nothing to measure" answer, not an error. RK-14
  made both calls take a `benchmark` (RK-13's parameter; `DEFAULT_BENCHMARK`, `VWCE.DE`, mirrors
  portfolio's default) and parse what portfolio measures against it: each window's `relative`
  figures (`RELATIVE_FIGURE_KEYS`, a dict like `figures`), a `BenchmarkStatus`, and on the
  backtest a `BacktestBenchmark` that adds the growth line. All are read as required keys, like
  `risk`. A relative figure is never null, though a backtest window's whole `relative` is when
  the window isn't covered. The benchmark's growth line must have one value per growth date and
  no null point (it is null as a whole, with `growth_reason`, never in part), and a growth line
  with no growth series is a contract break. RK-23 added `look_through` (`POST
  /risk/look-through`, RK-22) and its `LookThrough*` types. Its weights stay `Decimal` and must
  be fixed-point strings, as portfolio serves shares: a JSON number would mean the contract
  moved to floats. `coverage` and `dimensions` must carry exactly `LOOK_THROUGH_COVERAGE` and
  `LOOK_THROUGH_DIMENSIONS`, so a missing dimension can't silently drop a table and a new one
  can't silently go unshown. RK-20 added `what_if` (`POST /risk/what-if`, RK-19) and its
  `WhatIf*` types. `rows` must carry every `WHAT_IF_ROW_KEYS` key and each row an "after"
  figure, so a row can't go missing or show a blank. The flags (`capped`, `survivorship`,
  `shortened`, `improves`) must be real booleans, since a misread `survivorship` would drop
  R14's warning. The before/after weights aren't parsed: the page shows only the candidate's,
  and what isn't read can't break. RK-29 added `rank_candidates` (`POST /risk/what-if/ranking`)
  and `CandidateRanking`: each ranked row must carry exactly `RANKING_ROW_KEYS`, reusing the
  what-if's row parser.
- `contributions_view.py` (CT-5) — pure. `build_contributions_view` turns portfolio's
  `Contributions` into the page's `ContributionsView`: the tiles (`ContributionTiles`, with
  `gap_label`'s wording), the rows newest first with `SOURCE_LABELS`, and the accounts
  estimated from net trades. Since CT-6 also the chart's data island
  (`build_contributions_chart_payload`: months, each month's net and the running total, summed
  in Decimal). See "Key decisions" in [`architecture.md`](architecture.md).
- `rebuild_outcome.py` (UI-7) — pure. Turns the two rebuild statuses into the confirmation
  banner's one sentence; see "Key decisions".
- `portfolio_view.py` (task 12) — pure, I/O-free reshaping of what `routes.py` fetches for
  `GET /accounts/holdings`: `filter_open_positions`, `aggregate_portfolio_returns`, and (UI-6)
  `summarize_latest_returns` and `build_holdings` with its `HoldingRow`, and (UI-7)
  `unmapped_for_account` (TA-5, see "Key decisions"), and (UI-11) `summarize_accounts` with its
  `AccountOverview`, for `GET /`, and (PF-4) `build_portfolio_holdings` (weight over priced
  rows only) and `unmapped_across_brokers`, and (PF-6)
  `build_portfolio_chart_payload`, for `GET /portfolio`. No FastAPI/httpx dependency, tested in isolation, mirroring how `portfolio`'s own
  `returns/calculator.py` is a pure function.
- `formatting.py` (UI-5) — pure display formatters (`money`, `signed_money`, `qty`, `pct`,
  `date`, UI-6's `share` and `delta_class`, UI-8's `native_money`, RK-9's `pct1`,
  `signed_pct1` and `ratio` for risk figures, spec §10's one decimal and two, and RK-20's
  `signed_points1` and `signed_ratio` for the what-if's changes) plus the `FILTERS` mapping `app.py` registers as Jinja filters; see [`ui-architecture.md`](ui-architecture.md).
- `api/overview.py` (UI-11) — `GET /`, on its own router (like `api/theme.py`) because
  `routes.py` is near the 64KB file limit. It renders through `routes._render`, so the
  `_finish` header merge stays in one place.
- `api/holdings.py` — `GET /accounts/holdings`, one account's holdings, tiles and chart, on its
  own router for the same file-size reason. Moved out of `routes.py` unchanged when the (since removed) growth
  view was added (as `api/portfolio_page.py`, serving `/portfolio`; PF-2 renamed both); it still
  renders through `routes._render` and shares `routes.py`'s account-page header helpers with the
  transactions and import pages.
- `api/portfolio.py` — `GET /portfolio`: the combined page across accounts (PF-4) and the 308
  from the old per-account URL (PF-2), in one handler (see "Key decisions"). Also owns Portfolio's
  sub-nav tabs (CT-4): `portfolio_nav_context` builds what `partials/_portfolio_subnav.html` reads.
- `api/contributions.py` (CT-5) — `GET /portfolio/contributions`, the Contributions tab, on its
  own router for the same file-size reason as `api/overview.py`. One `get_contributions` call,
  rendered through `routes._render` into `portfolio_contributions.html`.
- `api/labs.py` (LB-6) — `GET /labs`, the Labs backtest page, on its own router for the
  same file-size reason as `api/overview.py`. Fetches holdings, then the backtest for the
  `?period=` the chart shows (LB-8), each failing on its own. LB-7 added the edited mix: the
  ticker list is fetched alongside the holdings, or alone for an edited mix, which needs no
  holdings. RK-9 added `?risk_window=`, the window the risk comparison shows. Every window is
  in the one backtest response, so it changes only the rendering, and the backtest's `risk`
  section gets one log line (end date, the common window's start and what limits it, windows
  covered, and the risk-free status). RK-14 added `?benchmark=` (`benchmark_param.py`), sent
  with the backtest. Unlike the window it reruns a different backtest, so its form re-sends the
  rest of the query as hidden inputs; the log line adds the benchmark, whether it is available,
  and whether it has a growth line. LF-2 added `?rebalance=` (none, monthly, quarterly or
  yearly; none when absent or anything else, logged), sent with the backtest. It changes the
  table, the chart and the risk section together, so its switch is plain links that reload the
  page, never a section swap. It is a view choice like the period, not saved with a lab.
- `labs_risk_view.py` (RK-9) — pure: how the backtest's `risk` section is shown. The mix's
  grid of measures by window (`build_mix_grid`), the mix and its assets over one window
  (`build_comparison`), and the drawdown chart's island (`build_drawdown_payload`). It sits
  apart from `labs_view.py` because it owns the wording of a statistical estimate (its format,
  its greyed reason, its flags' notes), where `labs_view.py` owns which holdings make the mix.
  An unknown flag shows its code and is logged, never dropped. RK-14 added `RELATIVE_MEASURES`,
  the four figures against the benchmark, as a group of grid rows and four comparison columns.
- `benchmark_param.py` (RK-14) — pure: `chosen_benchmark`, what `/labs` and `/risk` send for
  `?benchmark=`. Its own module because both routers share it and neither imports the other.
  It catches only what portfolio would reject (over 20 characters, a 422 for the whole
  backtest). An untracked ticker is still sent, because portfolio answers it with a 200 and a
  reason, so web keeps no second copy of the tracked list.
- `labs_mix.py` (LB-7) — pure: the edited mix's query-string contract (`parse_mix`,
  `canonical_query`) and its checks (`check_mix`). It sits apart from `labs_view.py` because it
  owns a different thing: what the user typed and whether it can be sent, where `labs_view.py`
  derives a mix from holdings. The query string is the whole state: even a saved lab (LF-1)
  opens as a link to its mix.
- `api/saved_labs.py` and `saved_labs_view.py` (LF-1) — saving and deleting a named mix
  (`POST /labs/saved`, the delete's page and POST), and the pure part: a lab's open link, which
  saved lab `/labs` shows, and the `saved`/`lab_deleted` flags every link drops. Its own router
  for `routes.py`'s size. Client: `list_saved_labs`, `save_lab`, `delete_saved_lab`, with their
  own 404/409 errors (`SavedLabNotFound`, `SavedLabNameTaken`). See [`labs-ui.md`](labs-ui.md).
- `labs_view.py` formats the growth chart's data island and the backtest's coverage notes.
  `api/labs.py` reads the default weights from portfolio through `PortfolioClient.get_holdings_mix`.
- `api/risk.py` (RK-12) — the Risk pages, on their own router for the same file-size reason.
  UX-6 split the one page into four routes under one sub-nav: `/risk` (ex-post),
  `/risk/ex-ante`, `/risk/what-if` (the what-if and the ranking) and `/risk/concentration`.
  Each loads only its own sections, so a view no longer pays for all five; *rejected: one page
  with collapsible sections*, which still loads every section, *and JS tabs*, which need a
  separate no-JS fallback (see [`risk-ui.md`](risk-ui.md)). Each section has its own loader
  returning its data or the notice to show in its place, so one failing section never takes
  its page down. Every page but ex-post measures today's mix, so each starts with one
  `GET /holdings/mix` (`_load_mix`); a failed mix call shows its notice in each of that
  page's sections. The what-if page's two loaders then run concurrently on that one mix. A stale or
  all-covering `?exclude=` is dropped in web and logged (`_sent_exclusions`), so an old link
  never becomes portfolio's 422. It is ex-ante's, and the what-if and the ranking resolve it
  the same way, so their "before" is the mix the ex-ante page shows; the look-through always
  gets the whole mix. The what-if form is checked first (`risk_what_if_view.parse_what_if`),
  and an empty form or one with errors makes no call: a 422 would show as a failed section,
  not as the field to fix. RK-29's ranking runs only when its form is sent: it costs two
  data-store calls per tracked ticker. RK-14 added `?benchmark=` and the ticker list for its
  field, fetched concurrently with the figures and failing on its own, as on `/labs`. The
  sub-nav carries the whole query (`_with_query`), so each page's controls survive a trip to
  another, as they did on one page.
- `risk_view.py` (RK-12) — pure: `build_ex_post_table`, the ex-post summary table (measures as
  rows, windows as columns) with each figure's greyed reason, its metadata `title` and its flag
  markers, plus the legend of the flags present. The template only lays it out. RK-14 added
  the relative rows, built the same way, and the benchmark they are measured against. RK-18
  made its cell, title and legend helpers public (`figure_cell`, `figure_title`, `legend_for`,
  `SUMMARY_ROWS`) for the ex-ante section, rather than keeping a second copy.
- `risk_ex_ante_view.py` (RK-18) — pure: `build_ex_ante_section`, the ex-ante section (the
  constant-weight summary, the decomposition and its insight note, the € tail figures, the
  heatmap's squares and buckets, RK-26's FX decomposition table, and the window, exclude and
  include links). Its own module because it has five parts of its own; it reuses `risk_view`'s cells so the two sections'
  figures read alike. See "Risk page" in [`risk-ui.md`](risk-ui.md). RK-23
  made the default mix's left-out wording public (`mix_left_out`) for the concentration section.
- `risk_concentration_view.py` (RK-23) — pure: `build_concentration_section`, the concentration
  section (the coverage split and the unmapped funds, the currency table's two views, sector,
  country and asset class, the top names, each table's "show all" split and bars, and what was
  left out). Its own module for the same reason as the ex-ante one; see "Risk page" in
  [`risk-ui.md`](risk-ui.md).
- `risk_regime_view.py` (RK-28) — pure: `build_regime_section`, a section's regime table
  (the regimes grouped by dimension, each with its own and its measured dates, the four cells
  and the short-regime legend, or why there are none). Ex-post and ex-ante each build one from
  their own response, so it isn't part of either section's module. The router carries it beside
  the rolling charts in `api/risk.py`'s `_Extras`. See "Risk page" in [`risk-ui.md`](risk-ui.md).
- `risk_rolling_view.py` (RK-25) — pure: `chosen_pair` (the rolling correlation's pair from
  `?corr_a=&corr_b=`, or the default), `build_rolling_charts` and `build_correlation_chart`
  (each chart's data island, its summary in words and its gap notes, and the pair picker). Its
  own module, not part of the ex-ante one, because ex-post draws the same charts. See "Risk
  page" in [`risk-ui.md`](risk-ui.md).
- `risk_what_if_view.py` (RK-20) — pure: `parse_what_if`, the form's checks and the request
  it makes, and `build_what_if_section`, the before/after table, the threshold and why there's
  nothing to compare. It reuses `risk_view`'s cells and legend, and `labs_mix.parse_weight`
  (public for it) so a weight is read one way on both pages. See "Risk page" in
  [`risk-ui.md`](risk-ui.md).
- `risk_ranking_view.py` (RK-29) — pure: `parse_ranking`, the form's weight, order and 1Y
  check, and `build_ranking_section`, the numbered rows, greyed and unranked candidates and the
  order links. It reuses `risk_view`'s cells and the what-if's change filters. See "Risk page"
  in [`risk-ui.md`](risk-ui.md).
- `api/tickers.py` (TK-8) — the Tickers pages, on their own router for the same file-size
  reason, rendering through `routes.py`'s helpers so CSRF and cookie handling stay identical.
- `ticker_status.py` (TK-8/TK-9) — how a tracked ticker's status reads (labels, a holding's
  price note), and `statuses_from`, a holding page's statuses from `ticker_names.load_tracked`'s
  rows. Its own module so `api/holdings.py` and `api/tickers.py` share it without importing each
  other.
- `ticker_names.py` (UX-1, UX-2) — `load_tracked`, every tracked ticker from one unfiltered
  `list_tracked_tickers` call, and `load_names`, those rows as the page's
  `{ticker: display_name}` for the `ticker` macro and the pickers. A failure returns `[]`/`{}`:
  a name is cosmetic, so the page shows bare tickers rather than an error.
  - *Unfiltered, not filtered to the page's tickers.* The pickers offer every priced ticker
    (~1.3k, mostly fund constituents), too many `ticker=` params for one query string, and only
    tracked tickers have a name: the YAML's handful plus user requests, capped by the daily
    limit. So one small call covers a page's pickers, tables and prose, and no route has to
    collect tickers from Risk's nested view models, where one would be easy to miss.
  - *Known cost:* the response grows with the tracked list. If that reaches thousands, ask for
    the page's own tickers again (and a separate call for the pickers).
- `static_assets.py` — `make_asset_url`, the content-versioned `/static` and `/brand` URLs
  behind the `asset_url` Jinja global that `app.py` registers (see "Asset URLs are versioned by
  content" above). It needs no upstream client.
- `api/transactions_list.py` (TA-3) — the transaction log, `GET /transactions`, moved out of
  `routes.py` when it gained filters and paging, on its own router for the same file-size
  reason as `api/overview.py`. It reads the filter form (`parse_filters`), asks `portfolio` for
  one page, and builds the Newer / Older / Clear links. It renders through `routes.py`'s helpers
  and shares its `_TRANSACTION_TYPES` and outage message with the add form's recent list there.
- `api/deletion.py` — the deletes: `GET`/`POST /transactions/delete` and
  `GET`/`POST /accounts/delete`, on their own router for the same reason as `api/overview.py`,
  rendering, redirecting and checking CSRF through `routes.py`'s helpers.
- `api/editing.py` (TA-1) — the transaction edit: `GET`/`POST /transactions/edit`, on its own
  router for the same reason. It reads the row through `deletion.py`'s
  `_transaction_page_context` (portfolio has no single-transaction read, so both pages search the
  account's log). It parses the form with `routes.py`'s `_parse_transaction_form`, so an edit is
  checked exactly as a new entry is, with portfolio's own validation the final gate.
- `api/account_rename.py` (TA-2) — the account rename: `GET`/`POST /accounts/rename`, on its own
  router for the same reason. A page with one field rather than a dialog: a rename needs no
  confirmation, and the page works without JS. Every check on the label (blank, too long, taken)
  is portfolio's, shown on the page with what was typed kept. The redirect back to `/accounts`
  carries only the outcome (`renamed=1`, `same` or `0`), never the label, for the same reason as
  the delete's banner.
- `transaction_counts.py` — `load_transaction_counts`, each account's transaction count for
  an account delete's warning. Its own module, like `ticker_status.py`, so `routes.py` (the
  accounts list) and `api/deletion.py` (the confirmation page) share it without importing each
  other.
- `api/glossary.py` — `GET /glossary`, on its own router for the same file-size reason as
  `api/overview.py`; it needs neither upstream client.
- `api/theme.py` (UI-3) — the theme cookie, `POST /theme` on its own router, the
  `theme_context` context processor, and `safe_next`. It's a separate module because it's
  self-contained and needs neither upstream client.
- `api/{app,deps,routes,csrf,security_headers,htmx}.py` — app assembly and lifespan (opens/closes
  one shared `httpx.AsyncClient` per upstream service: auth, portfolio, agent and data-store), FastAPI dependencies (`require_user`,
  `require_admin`, `optional_user`, `client_ip`, `get_auth_client`/`get_portfolio_client`/`get_datastore_client`, and friends), the route
  handlers, the CSRF helpers, the security-headers middleware, and `htmx.py`'s
  `is_htmx`/`htmx_or_redirect` (shared by `routes.py`'s redirects and `app.py`'s `AuthRequired`
  handler, so every redirect in the app picks htmx-partial vs. full-navigation the same way, and `swap_target`/`vary_on_swap`
  (UX-10: `/labs`, `/risk/ex-ante` and `/risk/what-if` answer a section switch with that
  section and its out-of-band carriers, from a `*_swap.html` template; see "Section switches"
  in [`ui-architecture.md`](ui-architecture.md)).
- `templates/`, `static/` — Jinja2 templates (`base.html`, which holds the skip link, the
  top nav and the theme toggle, plus one per page; `partials/_form_errors.html` for the htmx swap
  target; `partials/_banner.html`, the message macro, and `partials/_logo.html`, the two-logo
  pair (UI-12); `partials/_account_header.html`, included by every account-scoped page;
  `partials/_portfolio_subnav.html` (CT-4), Portfolio's Holdings and Contributions tabs;
  `partials/_delta.html`, the gain/loss-colored figure macro shared by home and portfolio;
  `partials/_ticker.html` (UX-1), a ticker with its full name in a tooltip;
  `partials/_fold.html` (UX-7), the `<details>` that folds secondary detail;
  `partials/_delete_dialog.html`, the confirmation dialog macro, and
  `partials/_transaction_summary.html` and `partials/_account_summary.html`, the one line
  naming what a delete takes, which a dialog and its confirmation page
  (`transaction_delete.html`, `account_delete.html`) both show; `account_rename.html`, the
  rename page;
  `account_not_found.html`, their shared 404; `pedro.html` with `partials/_pedro_body.html`,
  the chat's body shared with the panel, and `partials/_pedro.html`, its message and ending
  macros (PD-25); and `error.html`, every other error page) and
  `web.css` and `layout.css` (UX-11, the page grids, split off to keep both under 64KB) and
  `pedro.css` (PD-25, the chat panel, logged-in pages only) plus
  vendored `htmx.min.js`. Same-origin scripts: `htmx-error-swap.js` (also the
  generic failure banner, UI-12), `chart_theme.js` (LB-8, the theme colors and redraw every chart shares; since RT-4 also
  `formatEur`, `zeroAlignedRanges` and chart animation off under reduced motion, its pure
  functions unit-tested under `node --test` in `tests/js/`), `portfolio_chart.js`,
  `labs_chart.js` (LB-8, the Labs growth chart), `labs_drawdown_chart.js` (RK-9, the mix's
  drawdown under it; both take `formatPct` from `chart_theme.js`), `risk_rolling_chart.js`
  (RK-25, every Risk rolling chart, from its data island; one in a closed fold is drawn when
  the fold first opens, UX-7), `contributions_chart.js` (CT-6, the Contributions page's monthly
  bars and running total), `risk_anchor.js` (UX-6, sends an
  old `/risk#section` link on to its sub-page; a fragment never reaches the server), `section_swap.js` (UX-10, focus, announcement and busy state for a section swap), `theme.js` (UI-3, applies a theme
  switch in place), `ticker_tooltip.js` (UX-1, Escape closes a ticker's name tooltip), `account_menu.js` (UX-4, closes the header's account menu on Escape, an outside click or focus leaving it), `transaction_form.js` (UI-9, shows the manual-entry fields the chosen type
  and currency need), `password_toggle.js` (UI-12), `confirm_dialog.js` (opens a delete's
  confirmation as a dialog in place of its page), and `holdings_breakdown.js` (shows and hides a
  `/portfolio` holding's per-account breakdown from its ticker), and `labs_form.js` (LB-7, adds
  rows to the Labs mix form in place; UX-8, scrolls an added row into view in a long mix's box
  and makes that box a keyboard-scrollable region), and `pedro_panel.js` (PD-25: the panel's
  toggle and its cookie, and sending a message by fetch, putting each streamed fragment in
  place; [`chat-ui.md`](chat-ui.md)).
- `cli.py` — `web serve` only, mirroring `auth serve`'s lazy-import-uvicorn shape.
- `scripts/review_pages.py` (UI-13) — a developer tool, not part of the package and not an
  entry point of the service. It screenshots every page against fake clients and checks
  contrast, focus, sideways scroll, tables overflowing their cards and chart sizing, at phone,
  tablet, desktop and wide widths; see [`ui-architecture.md`](ui-architecture.md). `--serve`
  (RT-4) keeps that app running on 127.0.0.1 to explore instead.
  Playwright comes from the workspace `dev` group. Its fake clients and their review data are
  `scripts/review_fakes.py` (split out in RK-23, when the script reached 62 KB).
