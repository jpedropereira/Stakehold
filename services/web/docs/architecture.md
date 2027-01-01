# web architecture

**Status: foundation, auth pages (task 10), portfolio entry UI (task 11), portfolio view UI
(task 12), and dark mode (UI-3) implemented.**

## Responsibility

`web` is the user-facing surface of Stakehold. It renders the application in the browser and
calls [`portfolio`](../../portfolio/docs/architecture.md), `data-store`,
[`auth`](../../auth/docs/architecture.md) and [`agent`](../../agent/docs/architecture.md) on the
user's behalf — it owns no data of its own. The AI-processing consent set on the settings page is
`agent`'s.

## Stack

- **FastAPI + Jinja2** — server-rendered HTML, not a separate JS/TS SPA.
- **htmx**, vendored into `static/vendor/htmx.min.js` rather than loaded from a CDN — the app
  works offline and needs no script-src CDN exception in the Content-Security-Policy. Used today
  for auth forms (`hx-post` swapping an error partial); the same routes render a full page when
  the `HX-Request` header is absent, so the forms work with JS off.
- **Plain CSS** with custom properties — no Tailwind, no component kit, no CSS framework. Two
  token layers (UI-1):
  - *Brand tokens* (`--stone`, `--parchment`, `--gold`, `--font-*`, `--text-*`, …) live in
    `brand/tokens.css`, the brand's single source of truth.
  - *Semantic aliases* (`--surface`, `--surface-raised`, `--text`, `--text-muted`, `--border`,
    `--border-control`, `--accent`, `--on-accent`, `--gain`, `--loss`, `--focus-ring`) are
    defined in the
    `:root` block at the top of `static/web.css`. That block and the dark-theme blocks after it
    (see "Theme" in [`ui-architecture.md`](ui-architecture.md)) are the only places in the file a brand *color* token may
    appear. Every rule styles through the aliases, so the dark theme re-points about ten aliases
    instead of rewriting rules one by one.
    `--on-accent` exists separately from `--text` because text on a gold button stays stone in
    either theme, while body text flips. `--focus-ring` is `--gold-deep`, not gold: gold on
    parchment is about 2.2:1, under WCAG's 3:1 minimum for a focus indicator. UI-1 first used
    stone, which also passes. UI-2's signed-off charter chose deep gold so focus still reads as
    the brand accent. `--border-control` exists separately from `--border` for the same 3:1
    rule: `--border` is a decorative hairline (about 1.3:1), fine for dividers, but a form
    control's edge is what identifies the control. An alias is never named after the brand
    token it points at (`--x: var(--x)` is a CSS cycle, so the property becomes invalid), which
    is why the alias is `--border-control` and the brand token is `--control-border`.

  The same block holds a spacing scale (`--space-1`…`--space-8`, 4–64px) and `--content-max`.
  Pages are built from a few shared components (`.card` with `.card-narrow`/`.card-wide`,
  `.field` wrapping a label and its control, and `.btn` with `.btn-primary`/`.btn-ghost`) instead
  of per-page copies, and every interactive element gets a deep-gold `:focus-visible` outline.
  `tests/unit/test_templates.py` enforces all of this mechanically: no hardcoded hex value, no
  brand color token outside the theme blocks (the list is read from `tokens.css`, so new brand
  colors are covered automatically), no CSS class that no template uses, no template class
  that `web.css` doesn't define, and no form control bordered with `--border`.
  `tests/unit/test_brand_contrast.py` measures each alias against both surfaces for WCAG AA, in
  each theme, and rejects a self-referencing alias.
- **`async def` route handlers and dependencies**, backed by one `httpx.AsyncClient` opened in
  the FastAPI lifespan. Every route ultimately does at least one `auth` call (`require_user`/
  `optional_user` alone means that's true even for `GET /`), and FastAPI dispatches every sync
  route/dependency through Starlette's shared threadpool -- capped at a fixed number of OS
  threads for the whole process (AnyIO's default `CapacityLimiter`), regardless of how idle the
  event loop is. Async keeps each request's wait on `auth` bound to one coroutine instead of one
  of those threads, so concurrent visitors aren't capped by that pool. (`auth` itself stays sync
  for now -- its own per-request work is a handful of local Postgres queries, not an outbound
  call to another service, so the same argument doesn't carry over; see
  `auth/docs/architecture.md`, "Stack".)
- **Chart.js** (task 12), vendored into `static/vendor/chart.min.js` — the same htmx precedent:
  no CDN `<script src>`, so no `script-src` CSP exception is needed (see [`ui-architecture.md`](ui-architecture.md)).

## Key decisions

Presentation decisions (theme, chart, display formatting, the app shell, form scripts, and
feedback and error states) are in [`ui-architecture.md`](ui-architecture.md), split out of
this file for size, `/labs`'s in [`labs-ui.md`](labs-ui.md), `/risk`'s in
[`risk-ui.md`](risk-ui.md), `/macro`'s in [`macro-ui.md`](macro-ui.md) and the copy and glossary
in [`copy-ui.md`](copy-ui.md), each split out of that one. All five count as part of this
document under `.claude/rules/architecture.md`.

- **Server-rendered, not an SPA; `auth`'s session cookie is proxied, not reissued.** `auth` sets
  `Set-Cookie` itself (`auth/api/cookies.py`); `web`'s `AuthResult` (`auth_client/base.py`)
  carries that raw header value, and every route that receives one copies it onto its own
  response rather than rebuilding a cookie from a token in the response body. Cookie policy stays
  decided in exactly one place, in `auth`.
- **`AuthClient` is a Protocol (`auth_client/base.py`) with one real implementation
  (`auth_client/http_client.py`)** — the same split `portfolio`'s `DataStoreClient` uses. This is
  what makes `tests/unit/test_routes.py` runnable against a fake with no live `auth` service, and
  keeps HTTP status-code mapping in exactly one place.
- **Admin pages are gated here, in `web` (`api/deps.require_admin`).** `auth` owns the role
  (`users.is_admin`, granted only by the `auth user set-admin` CLI) and reports it on every
  session validation; `require_admin` builds on `require_user` and raises `AdminRequired`, which an
  app-level handler turns into a 403 page. The check happens on every request, against what
  `auth` just reported, so revoking admin takes effect on the next page load with no cached role
  to expire. `portfolio` doesn't re-check the role on the admin endpoints `web` will call: it
  already trusts its internal-secret caller for every user's data, and an admin check there would
  rest on the same trust (a forwarded flag), so it would add no protection the secret doesn't
  already give. `AuthClient` treats a missing or non-boolean `is_admin` as `False`, so the gate
  fails closed and a `web` deployed ahead of `auth` still lets everyone log in.
- **CSRF: a stateless double-submit cookie (`api/csrf.py`)**, not a signed/itsdangerous token.
  A random value is set in a cookie and re-embedded as a hidden form field; a POST is accepted
  only if the two match (`secrets.compare_digest` on encoded bytes, mirroring
  `auth/api/deps.py`'s `require_internal_secret` reasoning: comparing raw strings would raise
  `TypeError` on a non-ASCII forged value and turn a rejected request into a 500). No secret key
  or server-side store is needed: a cross-site forged POST can neither read the victim's cookie
  value nor have a `SameSite=Lax` cookie attached to a cross-site POST in the first place, so it
  can never submit a matching pair. The cookie name follows `cookie_secure`
  (`__Host-stakehold_csrf` vs. plain `stakehold_csrf`) because the `__Host-` prefix itself
  requires `Secure` — a fixed name would silently fail every local http request.
- **`client_ip` trusts only the raw socket address, never an inbound `X-Forwarded-For`
  (`api/deps.py`).** `web` is the public edge of the deployment; honoring a forwarded header here
  would let any caller spoof the address `auth`'s login/signup throttles key on. This is the
  mirror image of `auth/api/deps.py`'s own `client_ip()`, which *does* trust that header —
  correctly, because by the time it runs the caller has already proved it is `web` via the
  internal-secret check. When a real reverse proxy is added in front of `web`, the fix is
  uvicorn's `--proxy-headers` plus a `forwarded_allow_ips` allowlist, not trusting the header
  unconditionally from any source.
- **`web` sets `X-Forwarded-For` on every signup/login call to `auth`**, carrying `client_ip`'s
  result — the contract `auth/docs/architecture.md` describes under "Login throttling and user
  enumeration". Without it, every request `auth` sees looks like it came from `web`'s own
  container address, collapsing both throttles to one shared bucket.
- **`/health` does not probe `auth`.** Unlike `auth`'s own `/health` (which checks its schema),
  `web`'s is a plain `{"status": "ok"}` with no dependency check. `web` is meaningfully "up" —
  able to serve the login page, its own static assets — independent of whether `auth` currently
  is, and a dependent healthcheck would make a transient `auth` blip restart `web` too.
- **Security headers as middleware (`api/security_headers.py`)**: `X-Frame-Options: DENY`,
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, and a CSP allowing `'self'`
  plus `fonts.googleapis.com`/`fonts.gstatic.com` (`brand/tokens.css` `@import`s Google Fonts).
  No script-src exception is needed since htmx is vendored rather than CDN-loaded. The headers
  are set by one function, `apply_security_headers`, which the 500 handler also calls itself:
  Starlette runs an `Exception` handler in `ServerErrorMiddleware`, outside every user
  middleware, so that response would otherwise leave without the CSP (UI-12).
- **Brand assets are mounted, not copied.** `brand/` (tokens, logos) is mounted as `StaticFiles`
  at `/brand`, from a `WEB_BRAND_DIR` setting defaulting to the repo-root `brand/` directory
  resolved relative to `settings.py`. The Docker image instead sets `WEB_BRAND_DIR` to a path it
  explicitly `COPY`s the directory to. Either way there is exactly one `brand/tokens.css` on
  disk — AGENTS.md's "import it once" holds literally, not just by convention.
- **Asset URLs are versioned by content (`static_assets.py`).** Templates never write a
  `/static/...` or `/brand/...` URL by hand; they call the `asset_url` Jinja global, which
  appends `?v=` and the first 12 hex digits of the file's SHA-256 (StaticFiles ignores the
  query). Why: `StaticFiles` sends no `Cache-Control`, so a browser judges a cached file's
  freshness on its own, from its `Last-Modified`, and can reuse it for days without asking.
  With fixed URLs, a browser kept a stale `chart_theme.js` after `formatPct` moved into it, and
  the new drawdown chart threw and drew nothing. Changing a file now changes its URL, and an
  unchanged file keeps its URL and its cache. A hash is recomputed only when the file's mtime or
  size changes, so a page costs a `stat` per asset, and an edited mounted `brand/` file gets a
  new URL without a restart. An unknown path raises `UnknownAsset` at render instead of
  shipping a broken link. Rejected: `Cache-Control: no-cache`, which is simpler but costs a
  revalidation round trip per asset on every page load. Known gap: URLs inside a stylesheet
  (`tokens.css`'s Google Fonts `@import`) aren't versioned. None of them points at our own
  files today. A unit test fails if a template links an asset without `asset_url`.
- **`web` is the only browser-facing client of `portfolio`/`data-store`/`auth`, for now.**
  Unchanged from before task 10 — still what justifies `auth`'s cookie-based (rather than
  bearer-token) session model. (`portfolio` is also a client of `data-store`, server to server.)
- **`web` calls `data-store` directly for reference data that belongs to no user (MC-3), and
  only for that.** Macro series are the same for every visitor, so there is no user for
  `portfolio` to scope them to. Relaying them through `portfolio` would add a hop, a second copy
  of the contract and an outage dependency, and buy nothing. Anything tied to a user (prices of
  their holdings, FX for their transactions, tracked tickers) still goes through `portfolio`,
  which owns that scoping. Agreed when the Macro view milestone was planned.
  - *`datastore_client/` copies `portfolio_client/`'s shape:* a Protocol, the `httpx`
    implementation, one error hierarchy, and an `unconfigured.py` as `agent_client` has. It sends
    `Authorization: Bearer <secret>`, data-store's own scheme
    ([`read-api.md`](../../data-store/docs/read-api.md), "Security"), with the same
    `INTERNAL_API_SECRET` `portfolio` sends. data-store has one caller-agnostic secret, so web
    holds it as `WEB_DATA_STORE_INTERNAL_SECRET` rather than a credential of its own. Giving
    each caller its own credential would need data-store to accept several, and that gap is
    already recorded there.
  - *Optional, like agent.* With `WEB_DATA_STORE_API_URL` or `WEB_DATA_STORE_INTERNAL_SECRET`
    unset, `/macro` says its data isn't set up and makes no call. Every other page is unaffected,
    and an env file from before MC-3 still starts web. `/health` never probes data-store.
  - *Each series is its own call, fetched concurrently, and one failing leaves the others.* A
    404 (no stored rates) reads as "no data yet". Any other failure reads as "couldn't be loaded"
    and is logged as a warning (see [`macro-ui.md`](macro-ui.md)).
- **`HttpAuthClient` always sends an explicit (possibly empty) `Cookie` header (`auth_client/
  http_client.py`, `_headers`).** The one `httpx.AsyncClient` in `app.state` is shared by every
  concurrent visitor; httpx's client-level cookie jar auto-stores every `Set-Cookie` it sees and
  auto-attaches it to the next outgoing request that doesn't set its own `Cookie` header. Without
  this, a request racing right after another visitor's login/signup response could carry that
  visitor's session token to `auth`. Setting the header (even to `""`) makes the underlying
  `http.cookiejar` skip the jar for that request; `validate_session`/`logout` override it with the
  browser's real cookie.
- **`login`/`validate_session` disambiguate a 401 by `auth`'s response `detail` text
  (`auth_client/http_client.py`).** `auth` answers both a wrong password/expired session *and* a
  missing/wrong `X-Internal-Secret` with a bare 401 — collapsing them would report a drifted
  internal secret to the visitor as "wrong password" instead of surfacing the real outage. This is
  a soft coupling to `auth`'s exact hard-coded strings (`auth/api/app.py`'s exception handlers);
  if those wordings change, this needs to change with them. The safe failure mode if they drift
  apart is `AuthUnavailable`, not a wrong domain error, so a mismatch degrades to "can't reach the
  sign-in service" rather than a misleading message.
- **`PortfolioClient` (`portfolio_client/{base,http_client,errors}.py`, task 11) is a copy of
  `auth_client`'s shape** — a Protocol plus one real `httpx`-backed implementation — exactly as
  this document anticipated at task 9. It's simpler in one respect: `portfolio`'s own
  `errors.py` gives every domain exception a distinct HTTP status code (see
  `portfolio/docs/architecture.md`'s error-mapping table), so `HttpPortfolioClient` dispatches on
  status code alone rather than `auth_client`'s `detail`-string matching. It differs in another:
  `portfolio`'s 422s arrive in two shapes — `{"detail": "<message>"}` from a `PortfolioError`
  handler, or FastAPI's own `{"detail": [{"msg": ..., ...}, ...]}` from Pydantic request
  validation — normalized by one `_error_detail` helper into a single string. And unlike
  `HttpAuthClient`, no cookie-jar defence is needed: `portfolio` calls carry no browser session,
  `user_id` is sent explicitly as trusted input (matching `portfolio/docs/architecture.md`'s own
  "Conceptual entity model" stance), so the shared `httpx.AsyncClient` has nothing per-visitor to
  leak.
- **`InvalidPortfolioRequest`'s message is shown to the visitor verbatim, not mapped to canned
  copy.** `auth_client`'s errors carry fixed, hand-written messages per type
  (`_LOGIN_ERRORS`/`_SIGNUP_ERRORS`) because a wrong-password message doubles as user-enumeration
  defence. Nothing like that applies to a portfolio validation failure (a bad `fx_rate`, an
  unmapped broker, a malformed export row) — the server's own message is specific and actionable,
  so `_submit_portfolio_form` special-cases `InvalidPortfolioRequest` to render `str(exc)`
  directly rather than looking it up in a `error_messages` dict.
- **A successful manual-transaction add or file import redirects back to the same form**
  (`/transactions/new?account=<label>&saved=1`, `/transactions/import?account=<label>&imported=<n>`)
  rather than to the accounts hub — the first new redirect-target convention beyond task 10's
  always-go-home shape. Chosen to support entering several transactions for one account in a row
  without re-navigating each time; the query flag is read back by the same `GET` route to render a
  plain confirmation banner (`rows_saved`/`imported` in `--font-mono`/`--text-figure`, per the
  brand charter's numbers-only-in-mono rule). Since UI-7 `saved` is the count
  (`transactions_saved`), not a flag, so `saved=0` (a reference already recorded) and `imported=0`
  say "nothing new" instead of "saved". The redirect also carries `portfolio`'s follow-on rebuild
  statuses as `positions=` and `returns=`, omitted when an older `portfolio` doesn't report them.
  The banner turns them into one sentence via `rebuild_outcome.py`. That sentence is chosen from
  fixed copy keyed on a whitelist, so a hand-edited URL can't put its own text on the page, and an
  unknown status just leaves the banner at "Transaction saved.". *Rejected: a flash cookie
  instead of the query string.* It would be one more cookie, plus a CSRF-style read-once dance,
  just to hide two words from the URL. The admin mappings page already uses the query string
  (`rebuilt`, `failed`).
- **A broker-file import names its importer explicitly; it isn't inferred.** `portfolio` has
  two import routes, one per parser registry: a trades export (`POST /transactions/import`) and
  an account statement / cash ledger, which needs live FX lookups while parsing
  (`POST /cashflows/import`). A broker can have either or both: one has both today, so its
  kind can't be inferred from the account. Guessing from the file would mean a new
  "can you parse this?" method on the plugin Protocols. Instead the import page lists the kinds
  `GET /brokers` reports for the account's own broker, and the visitor picks one. Another broker's
  importers are never offered. Every transaction in an account then comes from that account's
  broker, which broker-scoped ticker mappings rely on, and which `portfolio` enforces anyway by
  looking the parser up from the account's `broker` column. Before this, the page only ever
  called the transactions route, so a cashflow-only broker could only be imported through the
  `portfolio` CLI.
- **The account's broker is picked from a list, with "Custom" for anything else.** It used to
  be a free-text field with a `<datalist>` hint. A broker typed in a different case from its
  installed key (`Acme` vs `acme`) got no importer, and only failed later, at import. Now
  the field is a `<select>` of installed brokers, plus "Custom" with a name field. A custom
  broker is for manual entry only: its import page says so instead of showing a form. A custom
  name equal to an installed broker ignoring case is refused, since it would recreate that same
  trap. If brokers can't be listed it's let through, rather than blocking account creation on an
  outage. The name field is hidden by a CSS `:has()` rule unless "Custom" is chosen: no JS is
  needed, and a browser without `:has()` just always shows it. `portfolio` itself still accepts
  any broker string (its CLI and manual entry must work with no plugin installed). The list is a
  `web` form constraint, not a data rule, and existing accounts are untouched.
- **`account_label` is always a query parameter or a hidden form field in `web` too, never a path
  segment** — the same reasoning `portfolio`'s own API documents (a label is free text that may
  contain `/`), applied here even though nothing forces `web`'s own routing to follow it.
- **`Form(...)` (a required FastAPI form field) treats an empty string as *missing*, not
  present-but-blank**, in the FastAPI/Starlette versions this repo pins — confirmed directly
  (`services/web/src/web/api/routes.py`'s account/transaction/import submit routes). A route that
  wants blank input to reach its own CSRF check and `portfolio`'s own validation, rather than a
  raw framework 422, must declare that field `Form(default="")` instead. `login_submit`/
  `signup_submit` (task 10) predate this finding and still use `Form(...)`; revisit if a blank
  email/password field is ever reported reaching the visitor as a raw JSON 422 instead of the
  intended form-error page.
- **Portfolio-level return aggregation is `web`'s own problem, solved in a new pure module
  (`portfolio_view.py`, task 12), not pushed onto `portfolio`.** `portfolio`'s `GET /returns` is
  per-ticker (`portfolio/docs/architecture.md`'s "Returns are served per ticker" note) — different
  tickers can have different trading-day calendars, so summing across them isn't a serialization
  detail. `aggregate_portfolio_returns` builds the sorted union of every `price_date` across every
  ticker in one account's `/returns` response, then walks each ticker's own series forward in
  lockstep with that union: a ticker missing its own row on a union date has its last-known row
  forward-filled (not priced that day ≠ worth zero that day), while a date *before* a ticker's
  first-ever row gets no contribution from it at all (not held/priced yet ≠ priced at zero). Per
  date, `market_value_eur`/`cost_basis_eur`/`dividends_received_eur`/`total_return_eur` are summed
  across contributing tickers, and `total_return_pct` is **recomputed** as
  `sum(total_return_eur)/sum(cost_basis_eur)` — never averaged from the per-ticker percentages,
  since those don't sum to a portfolio percentage. A companion `filter_open_positions` drops
  `quantity == 0` rows from `GET /positions`'s response (which intentionally doesn't prune closed
  positions) for the "current holdings" table, but keeps a negative quantity visible — that's a
  replay anomaly `positions/calculator.py` warns about but still computes, not a modeled short
  position, and hiding it would hide the thing a user most needs to notice.
- **No growth since inception in the portfolio views.** A time-weighted growth figure (from
  `portfolio`'s `GET /returns/growth` and `GET /returns/portfolio`) used to show as a tile on
  `/accounts/holdings` and `/portfolio`, a Growth % column on `/portfolio`, and a chart view on
  all three chart pages. It was removed at the user's request: that kind of performance analysis
  belongs to a dedicated backtesting module, not yet built. The "Total return" tile's % (return
  over current cost basis) is the only percentage the views show.
- **`GET /accounts/holdings` is per-account, read-only, and never triggers a rebuild.** It reads
  `portfolio`'s `account_label`-scoped positions/returns endpoints, so the view is one page per
  account (linked from `accounts.html` and the home overview). The page across accounts is
  `/portfolio` (PF-4, below). The route only displays whatever `position_snapshots`/
  `return_snapshots` rows already exist. `web` never calls a rebuild itself: `portfolio` rebuilds
  an account's positions and returns on every transaction write (see `portfolio/docs/flows.md`,
  "Positions and returns follow every transaction write"), and refreshes returns on a schedule
  ("Returns follow new prices"). An
  `AccountNotFound` from any of the positions, returns or latest-returns calls is treated as fatal
  (a distinct 404, "that account doesn't exist") rather than folded into the generic
  degrade-to-inline-error path `_list_accounts_and_brokers` (task 11) established, since a bad
  `account_label` has nothing partial to show either way; any other `PortfolioClientError`
  degrades only the part of the page that call feeds (holdings, chart, or tiles and table figures),
  mirroring `_list_accounts_and_brokers` exactly. An account with no
  positions and/or no return history yet renders as an ordinary empty state, not an error. Since
  UI-7 the page also says why figures are missing (see the next-but-one entry).
- **The old `/portfolio?account=X` URL answers a 308 to `/accounts/holdings?account=X` (PF-2).**
  The per-account page moved so `/portfolio` could be the combined page across accounts;
  bookmarks still carry the old URL, so it redirects rather than 404s. Permanent, because a
  browser caches it per URL, query included, so the bare `/portfolio` is never mistaken for it;
  308 because it is the code the agreed requirement names and it keeps the method. The query
  string goes on verbatim, so an encoded label stays encoded, and the path is fixed, so it can't
  be turned into an open redirect. Templates link to `/accounts/holdings` directly (a unit test
  checks no template contains `/portfolio?`).
- **`GET /portfolio` is the combined page, and the redirect still asks nobody who is logged in
  (PF-4).** One handler in `api/portfolio.py` branches on `account`. The redirect reveals nothing
  and its target requires login, so it costs no `auth` call; a `Depends(require_user)` would run
  before the handler could branch, so the handler calls `require_user` itself after the redirect
  check. **Sharp edge:** overriding `require_user` in `dependency_overrides` doesn't reach this
  page; tests override `get_auth_client` instead (`test_portfolio_flow.py`).
  The page requests `GET /holdings?group_by=security`. For listings with the same verified
  ISIN the toggle shows all tickers, and the breakdown shows each account, listing and price
  date. Missing prices are labelled against their own ticker. Account pages retain individual
  listings. Portfolio sums the values before web computes weights, so it is one call
  however many accounts there are, against the overview's one per account. It also calls
  `GET /accounts` and `GET /instruments/unmapped`, concurrently, each degrading on its own: the
  account list only tells "no accounts" (the first-run card) from "accounts holding nothing"
  (`/holdings` answers both with an empty list), and a failed list is never read as "no
  accounts". A failed `/holdings` shows a notice in place of the table and no tiles, never an
  empty table. The tiles come from `/holdings`' `totals`, not from the rows: totals count closed
  positions' dividends, the home page's rule, so the two pages agree. A holding is unpriced
  unless every account holding it has a return row (portfolio's rule, so no partial sum is
  shown); unpriced holdings say where their prices stand (`ticker_status.statuses_from`), read
  from the same tracked-ticker call that names every holding (UX-2).
  PF-6 adds a fourth concurrent call, `GET /returns/portfolio` (PF-5). It alone feeds the chart,
  so a failure shows a notice in the chart card and nothing else. The chart's island is portfolio's series as served
  (`build_portfolio_chart_payload`), never web's own aggregation, which groups by ticker alone.
- **`GET /portfolio/contributions` takes portfolio's figures as served (CT-5).** One call,
  portfolio's `GET /contributions` (CT-2), which combines the accounts, picks each account's
  source and computes the summary. `web` recomputes none of it, so Pedro and the page can't
  disagree. `contributions_view.py` only counts the months covered (the length of `monthly`),
  reverses the list to newest first, and collects the accounts estimated from net trades from
  the events' `source`, which portfolio sets per account. The page needs no `GET /accounts`.
  A user with no accounts gets the same "No contributions yet" as one with accounts but no
  contributions, which says nothing false. A failed call is a banner, never the empty state.
  The monthly chart (CT-6) draws from the same response's `monthly`. Web's one sum is the running
  total, a display of figures portfolio already sent, so it needs no other call.
- **The overview's totals (UI-11) sum each account's own summary.** `GET /` fetches the
  account list, then one `GET /returns/latest` per account, concurrently. Each account is reduced
  with `summarize_latest_returns`, and `portfolio_view.summarize_accounts` adds those summaries
  up, recomputing the percentage from the summed euros. Running `aggregate_portfolio_returns`
  over every account's rows at once would be wrong: it groups by ticker alone, so one ticker held
  in two accounts would merge into one series and only one account's row would count. Each
  account's call degrades on its own, `AccountNotFound` included (an account deleted since it was
  listed). A failed account is left out of the totals, and a notice says how many were. That row
  reads "Couldn't load figures", never "Waiting for prices", which is for an account with no
  return row yet. A failed account list shows a notice, never the first-run state. The route
  lives in its own `api/overview.py` because `routes.py` is near the 64KB file limit.
- **The summary tiles and holdings figures (UI-6) come from `GET /returns/latest`, not from the
  chart's `GET /returns` history.** The latest row per ticker is also the history's last point,
  so on this page the call is redundant: one extra concurrent request, and during a rebuild the
  tiles can briefly disagree with the chart's last point. It's taken anyway because UI-11's
  cross-account overview needs a cheap "current figures" read per account, and fetching every
  account's full history for that would not be cheap. Built and tested here, the method is ready
  for UI-11. `portfolio_view.summarize_latest_returns` is `aggregate_portfolio_returns`'s last point
  over those rows. Forward-fill makes every ticker contribute its own latest row, including a
  ticker whose prices stopped earlier, and the point's date is the newest one: the page's "Prices
  as of" date. Reusing it keeps one rule for the percentage (recomputed, never averaged). A closed
  ticker keeps a quantity-0 latest row (its returns run through its closing date), so its
  dividends stay in the account's total return, matching the chart. `build_holdings` joins each
  open position to its latest row by ticker. Quantity and average cost come from the position.
  Market value and unrealized return come from the row. Weight is a share of the summed market
  value of the holdings that *have* a row. A holding with no row yet is "waiting for prices"
  (UI-7, next entry) rather than counting as worth zero, and a closed ticker's
  leftover row isn't a holding at all. Weights keep full precision, so displayed weights needn't
  sum to exactly 100%.
- **What's still pending is said on the page, not left blank (UI-7).** A missing figure has two
  possible causes, and they surface in different places because of where the data stops:
  - *Waiting for prices.* There is a position but no return row yet: data-store hasn't priced
    the ticker, or the scheduled refresh hasn't run since. The holdings row shows "Waiting for
    prices" across its four figure columns. This only shows when `GET /returns/latest` answered.
    If that call failed, the row keeps its `—`s, because prices may well exist.
    `_PortfolioViewData.failed` records which calls degraded, so an outage's empty list is never
    read as "none yet". *Not split* into "data-store doesn't track this ticker" versus "not priced
    yet" (user's decision). That would cost one more call (`list_tickers`) for a case an admin
    fixes upstream anyway.

    **Ticker onboarding (TK-9) splits out the one case a user causes:** a ticker they added that
    data-store is still loading, or gave up on.
    - The page asks `portfolio`'s `GET /instruments/tracked-tickers` once, unfiltered, when it
      has any holding (UX-2). The same rows give each ticker's name and, for holdings with no
      return row, their status, so naming the holdings added no second call.
    - The row reads "Prices loading" (`pending`/`backfilling`), "Prices couldn't be loaded"
      (`failed`), or still "Waiting for prices" for anything else.
    - The decision above stands for those other cases. A failed status call leaves every such
      row at "Waiting for prices", which is true either way (`ticker_names.load_tracked`).
  - *Waiting for a ticker mapping.* An unmapped instrument never becomes a position, because
    `portfolio`'s positions rebuild drops it before it has a ticker. So it can't be a holdings
    row, and is shown as a notice under the Holdings heading instead. The notice shows even with
    zero holdings, which is exactly the case that used to look like a bug. It comes from
    `portfolio`'s per-user `GET /instruments/unmapped`, fetched as the page's fourth concurrent
    call and filtered by `portfolio_view.unmapped_for_account` to the account label (TA-5).
    Since labels are unique within a user, accounts at the same broker have independent notices.
    The portfolio view deduplicates the same report by kind and identifier. Admins get a link
    to `/admin/mappings`; everyone else is told an admin needs to map them. When the account
    header cannot confirm the account, the account notice is omitted.
  - A plain freshness line ("Prices update daily; returns are recalculated a few times a day.")
    sits next to "Prices as of" and in the no-history empty state. It names no interval because
    the refresh period is `portfolio`'s config (`PORTFOLIO_RETURNS_REFRESH_SECONDS`), not
    `web`'s.
- **The transactions list (UI-8) is newest first, filtered and paged by `portfolio` (TA-3).**
  UI-8 fetched the whole log and reversed it in `web`, because `portfolio`'s
  `GET /transactions` took no paging, filter or sort parameters, and that chunk added no
  `portfolio` endpoints. TA-3 added them to `portfolio` (all optional, so every other caller
  still gets the whole log oldest first) and `api/transactions_list.py` now asks for one page:
  `order=desc`, 50 rows, plus the date-range, type and ticker filters. Paging is Newer / Older
  with no page count. `web` asks for 51 rows and shows 50, and the 51st is what says an older
  page exists, so `portfolio`'s response stays a bare list with no count query behind it. A
  "page 3 of 7" would need a total, which is a contract change for every caller; nothing on the
  page needs it yet. The filters and the page are the URL (a GET form, as on Labs and Risk), so
  a filtered page can be bookmarked or reloaded and needs no JS. A filter `web` can't read lists
  nothing rather than falling back to the whole log. **Known limitation:** the edit and delete
  redirects (`deletion.py`, `editing.py`) land on the bare log, without the filters or page the
  visitor came from. Carrying a return URL through both flows is the fix. Until then, Back or
  the filter form gets them back.
  A failed call renders a banner and no table, never the "No transactions yet" empty state,
  because an outage must not read as an empty account. The type is a neutral badge (the
  charter's ink tag), never gain/loss colored, because a SELL or a WITHDRAWAL isn't a loss.
  Native figures (price, amount, fees) go through `native_money`. The frozen `eur_amount` is a
  muted second line under a non-EUR amount, rather than its own column: with a ninth column the
  table overflowed the 880px card at desktop width. Since LY-2 the page takes the full content
  width and the reference shows whole; between phone and about 1150px the table scrolls in its
  own box (`ui-architecture.md`, "Page width"). A stacked row still cuts a long reference off
  with an ellipsis, its full value in a `title` tooltip.

- **Pedro's chat (PD-25): `web` stands between the browser and `agent`, and renders every byte.**
  The design and its states are [`chat-ui.md`](chat-ui.md); what the routes do is
  [`endpoints.md`](endpoints.md). The decisions that shape the server side:
  - *No page view calls `agent`.* The panel's body loads after the page, and every `auth` or
    `agent` failure is a notice inside the panel, so `agent` being slow or down costs the pages
    nothing (agent's chat UX contract). `/health` never probes it.
  - *A delegated token per request*, asked of `auth` with the browser's cookie and never stored.
    `agent` takes the user from the token alone.
  - *Server-rendered fragments over SSE*, read by a fetch-stream script: the browser never builds
    markup, so `web`'s templates keep sole control of escaping, model text above all
    (`pedro_markdown.py`). Rejected: the htmx SSE extension, GET-only, so it couldn't carry the
    CSRF token or the message.
  - *One answer path for both browsers.* The script's request streams; a plain form post reads the
    same events to the end, then redirects. A message `agent` would refuse (empty, over its 4,000
    characters) is stopped here, so it reads as what it is rather than as "unavailable".
  - *A conversation id from the form is used only if it's a UUID*: it becomes a path segment of
    `agent`'s URL.

## Endpoint surface

Every route `web` serves, with what it requires and which upstream calls it makes, is in
[`endpoints.md`](endpoints.md), split out of this file for size.

## Modules

Each module's job is in [`modules.md`](modules.md), split out of this file for size.

## Pedro settings

`GET /settings/pedro` reads the choice in force (`GET /consent`), and `POST /settings/pedro/ai-processing`
saves `off` or `cloud_allowed` (`PUT /consent`). `local_only` isn't offered until there's a local
model.

- **Saving uses its own permission.** The page asks `auth` for a `consent:write` token only on
  Save; reading uses the same token as the chat. `agent` refuses to save with the chat's token.
- **The text is versioned.** `templates/partials/_consent_text.html` says what leaves the
  deployment. Each save sends `CONSENT_TEXT_VERSION`, which `agent` stores, so a choice records the
  words it was made under. A test pins the file's hash to the version. The form posts back the
  version it showed, and a save under another version is refused (409): a page opened before a
  deploy must not record agreement to words the user never saw.
- **Failures never guess a choice.** If the read fails, the form is disabled with nothing checked.
  A save that was never sent says nothing was saved (503). If `agent`'s answer is lost, it may have
  stored the choice, so the page reads consent again: the same choice under the same text counts
  as saved, and anything else says the save couldn't be confirmed (503), because it may still
  arrive. `agent` resolves consent before every run anyway.
- **Not configured is its own error** (`AgentNotConfigured`, a kind of `AgentUnavailable`), because
  "try again in a moment" would be wrong there. The page checks the client's `configured` before
  asking `auth` for a token, so a failing `auth` can't hide the reason.

The same page reads Pedro's model preference and the available models with the settings read
token. `POST /settings/pedro/model` validates CSRF and requests a `model_preference:write` token
to save or reset the choice through `PUT /pedro/model-preference`. Each setting has its own
form and feedback. The “Use default” label comes from agent's `default_model_id`, including
after a consent save reloads the page. It shows GPT-6 Luna with current cloud consent and
OpenAI configured, otherwise Haiku 5.5. Reset sends a null preference so later consent or
deployment changes can change the default. Choosing Haiku explicitly pins it.
The page shows standard input and output rates from agent's catalogue, and
a user can choose a model while AI processing is off. A lost save response is confirmed by
reading the preference back when possible. PD-43 adds the three OpenAI model labels and shows
only options agent reports. A saved unavailable choice remains visible as an explanation with a
reset option. The consent-v2 text discloses both Anthropic and OpenAI; a user with earlier
Anthropic consent can confirm the expanded consent on the same form before using OpenAI.
The chat panel renders `model_unavailable` and `provider_consent_required` from the stream
and saved run outcome with links back to settings.

## Deployment

The [linked worktree workflow](../../../docs/contributor-harnesses.md#isolated-worktrees)
uses the existing service image in a worktree-owned Compose project. Compose publishes web on the worktree's allocated loopback port and resolves upstream APIs
through service DNS. The shared worktree command verifies that binding before browser tests.

`services/web/Dockerfile` mirrors `services/auth/Dockerfile`'s reasoning exactly: built from the
repo root (not `services/web`) so `uv sync --frozen` can resolve the whole workspace lock, since
root `pyproject.toml` depends on every service. It additionally `COPY`s `brand/` and sets
`WEB_BRAND_DIR` to that baked-in path — brand assets are a build-time snapshot here, same as
application code, not mounted live.

`services/web/docker-compose.yml` on its own still starts `web` alone, pointed at whatever
`WEB_AUTH_API_URL`/`WEB_PORTFOLIO_API_URL` in `.env` say (by default, `localhost:8001`/`:8002` —
wherever `auth`'s/`portfolio`'s own standalone compose stacks publish their APIs). Task 13 added an
opt-in overlay, `services/web/docker-compose.stakehold-net.yml`, passed alongside the base file
with a second `-f`: it joins `web` onto `stakehold-net` (an externally-created Docker bridge
network — `docker network create stakehold-net`, once per machine) and overrides
`WEB_AUTH_API_URL`/`WEB_PORTFOLIO_API_URL` to `auth-api`'s/`portfolio-api`'s in-network addresses.
PD-27 added `WEB_AGENT_API_URL=http://agent-api:8003` to the same overlay, and MC-3
`WEB_DATA_STORE_API_URL=http://data-store-api:8000` (data-store's `api` already joins
`stakehold-net`, for `portfolio`). `agent-api` is never
published to the host, so the network is the only route to it, and in the stack only the shared
secret is left to `.env`. `auth` and `portfolio` gained matching overlay files of their own, joining their own `api`
containers (not `postgres`/`db-init`) to the same network. A single merged root compose file (via
`include:`) was tried and rejected: `auth`, `portfolio` and `data-store`'s compose files all name
their API service `api` — merging them into one project silently collapses three services into
one, since Compose merges by service key, not by file. The per-service overlay keeps every
service's own compose file byte-for-byte usable standalone, with no new prerequisite beyond the
one-time network creation. See `docs/smoke-test.md` for the full bring-up sequence.

## Talks to

- **`auth`** — login, logout, signup, and per-request session validation calls, server-to-server,
  carrying `WEB_INTERNAL_SECRET` as `X-Internal-Secret` and the browser's address as
  `X-Forwarded-For` on signup/login.
- **`portfolio`** (tasks 11–12) — account creation, manual transaction entry, broker-file import,
  transaction deletes, and (task 12) reading positions/returns, server-to-server, carrying
  `WEB_PORTFOLIO_INTERNAL_SECRET` as `X-Internal-Secret`. Rebuild triggers aren't called from
  `web`: `portfolio` rebuilds positions and returns itself on each transaction write, and
  refreshes returns on a schedule. `web` only reports the write's rebuild statuses (UI-7).
  Manual transaction forms fetch currency suggestions through portfolio's
  `GET /instruments/currencies`, which relays data-store's enabled currency codes.
  Ticker onboarding (TK-8) goes through `portfolio` too: its `/instruments/tickers/{t}/lookup`
  and `/instruments/tracked-tickers` routes pass straight through to `data-store`. So do Labs
  backtests (LB-5): `POST /labs/backtest` reads price and FX history from `data-store` on
  `portfolio`'s side, so `web` still never calls `data-store`. The same holds for the risk page
  (RK-12): `GET /risk/ex-post` fetches prices, FX and the risk-free rate on `portfolio`'s side.
- **Labs and the mix-based Risk pages read the default mix from `portfolio` (PD-30).**
  `GET /holdings/mix` supplies the weights and exclusion reasons shared with Pedro's reads.
  Ex-Ante Risk uses the EUR values from that same response for its monetary figures.
  Edited and saved Labs use the weights supplied with the mix.
- **`agent`** (PD-25) — Pedro's chat API: listing, reading and creating a user's conversations,
  and posting a message, whose answer streams back as SSE. Every call carries
  `WEB_AGENT_INTERNAL_SECRET` as `X-Internal-Secret` and a delegated token, asked of `auth`
  (`POST /tokens/delegate`) for that request, as `Authorization: Bearer`. agent takes the user's
  identity from the token alone. Optional: with `WEB_AGENT_API_URL` unset, the chat panel says
  Pedro is unavailable and nothing else changes. Besides the chat, `/settings/pedro` reads and saves the user's consent
  (PD-26). No other page view calls `agent`, and `/health` never
  probes it, so `agent` being slow or down costs the pages nothing (agent's
  [chat UX contract](../../agent/docs/architecture.md#chat-ux-contract-with-web)).
- **`data-store`** (MC-3) — only for non-user reference data: `/macro` reads
  `GET /macro/series/{source}/{code}` for its four series, carrying
  `WEB_DATA_STORE_INTERNAL_SECRET` as `Authorization: Bearer`. Optional: with
  `WEB_DATA_STORE_API_URL` unset, `/macro` says its data isn't set up and nothing else changes.
  Everything user-scoped still reaches `data-store` through `portfolio`, as above: positions and
  returns come back EUR-converted, computed against `data-store` on `portfolio`'s side (see
  "Key decisions").

All calls are server-to-server; the user's session identity is forwarded as needed, never exposed
to browser JS.

## Open questions

- **`require_user` cannot distinguish "logged out" from "`auth` is unreachable"** — both send the
  visitor to `/login` with no explanation. Acceptable for a hobby-scale deployment where `auth`
  being down is rare and short; revisit if that stops being true.
- Whether `web` will ever need to serve non-browser clients, which would push `auth` toward also
  supporting bearer tokens alongside cookie sessions.
- **Reverse-proxy `X-Forwarded-For` handling**: `client_ip()` reads only the raw socket address
  today. Once a real reverse proxy sits in front of `web`, the correct fix is uvicorn's
  `--proxy-headers` plus a `forwarded_allow_ips` allowlist — not trusting an inbound
  `X-Forwarded-For` unconditionally, which would let any external caller spoof it.
- **Service-to-service trust**: resolved for now via network isolation plus a shared internal
  secret — see [`auth`'s architecture doc](../../auth/docs/architecture.md#key-decisions). The
  stronger fix (signed identity assertions from `auth`) is deliberately deferred; see that doc's
  "Open questions" for the trigger to revisit it.

Closed by task 10: deployment shape for `web`'s own container (see "Deployment" above). Closed by
task 13: the multi-service network topology. The exact `auth` API contract (see
[`endpoints.md`](endpoints.md) and `auth/docs/architecture.md`'s own "Endpoint surface").

Closed by task 11: the exact `portfolio` API contract (see [`endpoints.md`](endpoints.md) and
`portfolio/docs/flows.md`'s own "HTTP API" section).

Closed by task 12: the charting library choice (Chart.js, vendored); the portfolio-level return
aggregation design (`portfolio_view.aggregate_portfolio_returns`); confirmed no direct `data-store`
call is needed for this view.

Closed by MC-3: whether `web` needs its own `data-store` client. It does, for reference data that
belongs to no user (see "Talks to").

### Pedro answer language

Pedro Settings reads the language preference from agent alongside AI-processing consent. Each
section has its own form and remains usable if the other section fails to load. Saving the
language requires the signed-in session, CSRF verification and a delegated `preferences:write`
token. A failed write response triggers a read-back before the page confirms the choice. Agent
applies a saved choice to Pedro's next answer in any conversation.
