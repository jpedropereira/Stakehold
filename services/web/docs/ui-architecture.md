# web UI architecture

The presentation half of [`architecture.md`](architecture.md): how pages look and behave in the
browser. That file keeps the server side (auth, CSRF, security headers, the upstream clients,
routes and the data they assemble); this one keeps the design system in use, the theme, the
chart, display formatting, page layout and the scripts that enhance forms. It's one document
split in two for size, so `.claude/rules/architecture.md` applies to both: a change to anything
described here updates this file in the same change.

## Key decisions

- **Ticker onboarding pages (TK-8, TK-9).**
  - **Status is a neutral badge** (the existing `.badge`, ink with a hairline): Queued,
    Loading, Ready, Couldn't load, plus an "Off" badge for a disabled ticker. Never gold or a
    gain/loss color, since loading isn't an action to take and a failure isn't a loss. The
    labels live once, in `ticker_status.py`.
  - **The lookup result tells the user what will happen before anything does.** An available
    symbol shows its name, exchange and currency (`mono`) and an "Add" button; the provider's
    spelling is what gets posted, not what was typed.
  - Every other outcome is one plain sentence in a warning banner, never an error: nothing
    went wrong, the symbol just can't be added. "Delisted securities may not be available" is
    said wherever a symbol isn't found.
  - **A minor-unit currency (`GBp`, `ZAc`, `ILA`) is shown as the provider spells it, with no
    warning.** It used to carry one ("its values will read 100 times too high"). data-store now
    rescales those prices to the major unit as it ingests them (IQ-1), so the warning was
    removed in the same change.
  - **No new CSS**: the pages reuse cards, `.field`, `.positions-table`, `.badge`,
    `.inline-form`, `.field-hint` and the banner macro.
  - A holding without prices reads "Prices loading" or "Prices couldn't be loaded" in the same
    spanning cell that read "Waiting for prices" (see `architecture.md`).

- **Responsive and accessibility pass (UI-13).**
  - *Stacked tables*: at 600px and below, the holdings and transactions tables become one block
    per row. The first cell (the ticker or the date) heads the block, and each other cell is a
    "label, figure" line. The label is drawn from the cell's `data-label` by
    `content: attr(data-label) / ""`. The empty alt text is there because the column header,
    still in the page but visually hidden, already names the cell for a screen reader; without
    it, every label would be read twice. Changing a table's `display` drops its table semantics
    in WebKit, so the templates set explicit `table`/`rowgroup`/`row`/`columnheader`/`cell`
    roles, which cost nothing at desktop width. This won over scrolling with an edge cue
    because, at 360px, a scrolling eight-column table shows about three columns at a time, and
    the figures a holding is read for (value, return) would be the hidden ones.
  - *Admin tables still scroll*: the mappings tables are an admin's desk tool, with forms in
    their cells. Their `.table-scroll` box is a focusable, labelled region (`tabindex="0"`,
    `role="region"`), so a keyboard can scroll it in browsers that don't make scrollers
    focusable on their own. It gets the same focus ring as everything else.
  - *Date input focus*: Chrome's `datetime-local` has a calendar button inside it that is a
    Tab stop of its own. While that button has focus, the input matches `:focus-within` but not
    `:focus-visible`, so the field gets the ring for `:focus-within` too.
  - *Review script*: `scripts/review_pages.py` serves `create_app()` against in-process fake
    clients, then screenshots every page in both themes at five widths: phone 360px, tablet
    768px, desktop 1280px, laptop 1440px and wide 1920px (LY-1). Laptop came with LY-4: it sits
    just under the split breakpoint (a 1480px window, 1391px of content; see
    [`layout-ui.md`](layout-ui.md)), so the stacked side of it is reviewed as well as
    the two-column side. A page entry can name an element to click
    once loaded, for a state only a click reaches, such as the transaction log's open delete
    dialog, or each chart view (total return, the default, plus market value, on all
    three chart pages). `--only` and `--width` narrow a run to some pages or widths. `--serve`
    (RT-4) runs no review: it keeps the same app and fake data running on 127.0.0.1 and prints
    its URL and the logins (any password), so a person or an agent's browser, through the
    Playwright MCP, can explore every state the review data has. The fake auth signs in its two
    viewers by email, the way the review sets their cookies. For each variant it
    also checks:
    - no sideways scroll, at every width: PF-4's table scrolled the page at tablet width for a
      whole task because the check only ran at phone width;
    - no table reaching past its card's content edge, unless it sits in a `.table-scroll` box,
      which is meant to scroll. A table that spills over its card doesn't always scroll the
      page (Transactions at 1280px didn't), so the first check alone misses it;
    - no `.table-scroll` box that scrolls while its `.split` shows two columns (LY-4). The
      breakpoint is chosen so the table column fits its table, and the check above skips
      anything in a `.table-scroll` box, so a breakpoint set too low would otherwise go unseen;
    - every chart canvas filling its `.chart-frame` (within 1px), 280 to 560px tall: 280 to
      480px stacked (LY-3), 320 to 560px in a `.split` column (LY-4).
      Comparing canvas to frame is the only check on the chart script and the CSS together:
      the JS unit tests (RT-4, below) cover the scripts' pure functions, not their layout. Without `maintainAspectRatio: false` the canvas falls back
      to 2:1 of its width, which at phone width is 144px inside a 280px frame. Where 2:1 of the
      width already lands inside the bounds (a frame about 560–960px wide), the two agree and the check
      can't tell;
    - every summary tile's figure on one line, inside its tile's content box. At a 160px tile
      minimum, `+€1,450.78` broke after its sign at phone and tablet, and unsigned six-digit
      figures ran up to 18px into the tile's padding. Neither scrolls anything or leaves the
      tile, so the overflow checks above couldn't see them;
    - WCAG AA contrast of every visible text element against the background actually behind
      it;
    - a visible focus indicator at every Tab stop, a date input's inner stops included;
    - no console errors.

    Fakes rather than the running stack, so it needs nothing up, shows the same data every run,
    and can't touch a dev database. It complements `test_brand_contrast.py`, which proves the
    alias pairs; the script proves how pages use them. The script is for a person to review,
    not a CI gate: it needs a Chromium download and takes about a minute, and screenshots would
    make a brittle pixel diff. Its own contrast check was chosen over axe-core to avoid a
    third-party dependency. It covers contrast and focus only, not labels or ARIA use. A unit
    test checks that its page list includes every `GET` page route, so a new page can't skip
    review. **Known limitation:** text drawn on the chart's canvas isn't measured. It's
    colored from the same aliases, which `test_brand_contrast.py` covers.

    *Baseline before the screen-layout chunk* (LY-1, 2026-10-12): 180 of 192 variants pass.
    The 12 failures are Transactions and its open delete dialog, both themes:
    - tablet: the 844px table runs past its 656px card, and the page scrolls sideways;
    - desktop and wide: the same table runs past its 816px card. It stays inside the page.

    The screenshots show the rest. At 1920px every data page is an 880px column with about 520px
    empty on each side (`/portfolio`, about 1070px wide, leaves about 425px), and the logo
    sits left of the cards.
    At 768px the account-holdings page's five tiles wrap four and one. LY-2 to LY-7 are
    compared against this. After LY-3 added the two market-value pages: 196 of 208, the same 12
    failures. After LY-2: 208 of 208. Transactions fits its full-width card from about 1150px
    and scrolls in its box below that; the logo lines up with the content edge. After LY-4,
    which added the laptop width: 260 of 260. `/portfolio` is two columns at 1920px and
    stacked at 1440px and below. After LY-5: 260 of 260. Account holdings is two columns at
    1280px and up, stacked at tablet and phone. After LY-6, which added Overview's two chart
    views: 280 of 280. Overview is two columns at desktop, laptop and wide, and stacked at
    tablet and phone. The tile-figure check (below) then came in with its fix: 280 of 280.
- **A summary tile is sized by its headline figure.** The figure is 22px mono, about 13px a
  character, and never splits across lines (`white-space: nowrap`): "+" alone above "€1,450.78"
  reads as two values. The tiles' grid minimum is 200px, 152px inside the padding, which holds
  11 characters ("+€14,206.48"). It was 160px, chosen so the account page's five tiles fit one
  row at 880px; that held only 8 characters. The cost: a phone shows one tile per row rather
  than two by two, and tablet fits three a row. From desktop width the full-width pages still
  fit five on one row. Shrinking the figure to fit was rejected, as the headline size
  is where the numbers do the talking. **Known limitation:** a figure past 11 characters (a
  seven-digit total, `€1,234,567.89`) still runs into the padding on the narrowest tiles;
  `review_pages.py` would flag it only if the fake data had one.
- **Feedback and error states (UI-12).**
  - *Banners*: every message is one macro, `partials/_banner.html`, in the charter's ink rule
    (chapter II): an icon and a bold lead word carry the meaning, never color, so errors use
    neither oxblood (a loss) nor gold ("act here"). Error and warning differ only by icon; a
    success has a hairline bar. The caller writes the content, `<strong>` lead first, so a lead
    can hold markup (the import count's mono figure). A form error's lead says which action
    failed and comes from `routes._ERROR_LEADS`, keyed by template, because
    `_render_form_error` is the one path every form error takes (CSRF failures included); the
    messages themselves are unchanged full sentences. `#form-errors` is an
    `aria-live="polite"` region, so an htmx-swapped error is announced.
  - *In flight*: each htmx form has `hx-disabled-elt="find button[type='submit']"` (htmx
    resolves `find` from the requesting form), so a slow submit can't be posted twice, and a
    `.htmx-indicator` busy line shown while htmx marks the form `htmx-request`. htmx 1.9 would
    inject those indicator rules as an inline `<style>`, which `style-src` blocks (the console
    error every page logged since htmx arrived); `base.html`'s `htmx-config` meta turns that
    off and `web.css` carries the rules. A no-JS post is unaffected: there is no double-post
    guard without JS, and the idempotency keys (a transaction's reference, an import's rows)
    are what make a repeat harmless.
  - *Unexpected failures*: `htmx-error-swap.js` still swaps only `X-Form-Error` responses, but
    any other failed htmx request (a 5xx, a branded error page, a lost connection) now puts a
    generic banner in the form's `#form-errors`, copied from a `<template>` in `base.html`, so
    the copy stays server-rendered and the page never looks like nothing happened.
  - *Error pages*: app-level handlers render `error.html` for Starlette's `HTTPException` (so
    routing's own 404 and 405 too; status and headers such as `Allow` kept),
    `RequestValidationError` (422) and any unhandled exception (500, logged as before). Like
    the 403 page, it's rendered without the user or a CSRF token: no nav, no theme toggle.
    Resolving the session would cost an auth call on every error, and could be what failed.
    The theme cookie still applies. `account_not_found.html` and `forbidden.html` stay
    separate, since they say something more specific.
  - *Auth pages*: the mark heads the login and signup cards (`partials/_logo.html`, shared with
    the header), and those pages empty `base.html`'s `header_mark` block so it isn't shown
    twice. Signup states the 12-character minimum (auth's own) up front.
    `password_toggle.js` reveals a show/hide button rendered `hidden`, so no-JS pages show no
    dead control.
- **The accounts page lists accounts first, and the create form is a card beside the list
  (UI-10, UX-11).** UI-10 folded the form into a `<details>` under the list, collapsed once the
  visitor had accounts, since creating one is rare by then. UX-11 gave the form its own card in
  a `.split-form` row (below), and the fold went: collapsed, the card would waste the column it
  was given. A first run (no accounts, and the list loaded) shows the two first steps in the
  list's card. A create error shows in the form's card. The list outage notice is its own
  `list_error`, in the list's card, never in the form's. A failed list is not a first run: no
  steps, notice shown. Each row's primary action is the account name itself, a link to its
  holdings. Transactions, Add and Import are `.btn-secondary` beside it. *Rejected: a gold
  `.btn-primary` per row*, since five accounts would mean five gold buttons competing with the
  one accent (charter, chapter II).
- **The import drop zone is the file input itself, enlarged and dashed; no script (UI-10).**
  Browsers accept a dropped file on a file input natively, and the input's own text names the
  chosen file, so a CSS-only zone keeps the strict CSP and works without JS. The cost: there's
  no highlight while a file is dragged over the zone. *Rejected: an invisible input stretched
  over a styled box*, which hides the chosen file's name, and a drag-state script, which is one
  more asset for a cosmetic gain. The stated limit comes from `routes._MAX_UPLOAD_MB`, the same
  constant behind the size check and its error message, so the copy can't drift from the cap.
  After an import, the summary (count plus rebuild outcome) links to the account's holdings and
  transactions, and the form stays below it as "Import another file".
- **Chart.js is vendored (`static/vendor/chart.min.js`), and the chart reads its colors from
  the semantic tokens at runtime rather than from a hardcoded hex value.** `script-src 'self'` (no CDN
  exception, no `unsafe-inline`, no nonce) rules out both a CDN `<script src>` and an inline
  `<script>` block with real logic — this codebase has never had one, and adding the first here
  would either be silently blocked by the browser or force a CSP weakening this task's own
  no-CDN framing argues against. The chart's numeric data is embedded via a non-executable
  `<script type="application/json">` data island in `account_holdings.html` (and, since PF-6, `portfolio.html`) (inspected as data, not run
  as script — needs no `script-src` permission to be read); the logic (`getComputedStyle(...)
  .getPropertyValue('--gain')` etc., and the `Chart` instantiation) lives in a same-origin
  `static/portfolio_chart.js`, loaded exactly like vendored htmx. `test_templates.py`'s new
  `test_templates_have_no_inline_executable_script` makes the "no inline `<script>` with logic"
  invariant mechanical rather than only reviewed by eye. The chart uses a `category` x-axis, not
  Chart.js's `time` scale, to avoid vendoring a second date-adapter dependency just to plot daily
  points — a calendar gap renders as an equal-width step rather than a proportionally wider one,
  an accepted v1 simplification. Since UI-3 it reads the semantic tokens (`--gain`, `--loss`,
  `--border`, `--text-muted`), not brand tokens, so it follows the theme. A canvas doesn't
  restyle itself, so it re-reads them and redraws on `stakehold:themechange` (the header toggle)
  and on a `prefers-color-scheme` change.
  Since LB-8 the color reading and that redraw live in `static/chart_theme.js`, loaded before
  each chart script, so `/labs`' chart shares them with this one rather than copying them.
- **Charts don't animate under `prefers-reduced-motion: reduce` (RT-4).** `chart_theme.js` sets
  Chart.js's default animation off while the query matches, and follows it if it changes. A
  default rather than an option per chart, because every chart script loads after
  `chart_theme.js` and none sets its own animation, so one place covers every chart, the next
  one too. It is an accessibility fix in its own right. It also makes the worktree screenshot,
  which asks for reduced motion, catch a chart at its final height: it caught CT-6's chart
  mid-animation.
- **The chart scripts' pure functions have unit tests under Node's own runner (RT-4).**
  `node --test services/web/tests/js/`, with no npm packages, since the repo has no JS build. The
  scripts stay classic scripts (the CSP allows no inline code, and the pages load no modules),
  so a test runs `chart_theme.js` unmodified in a bare `vm` context and calls what it puts on
  `window`. A function worth testing moves into `chart_theme.js`, out of a chart's closure: so
  far `formatEur`, `formatPct` and `zeroAlignedRanges`. The `js-tests` pre-commit hook runs them
  when a static script or a JS test changes, with the Node on PATH, and CI sets up Node before
  its pre-commit run. pre-commit's `language: node` would fetch its own Node, but only to
  install an npm package, which this has none of.
- **The chart's view toggle and date ranges (UI-6) work client-side over the one data island.**
  The island carries `market_value_eur` and `total_return_eur` per day, so switching between
  "Total return" and "Market value", or between 1M / 6M / 1Y / All, never makes a request. A
  range counts back from the *last data point's* date, not from today, so an account whose prices
  stopped updating still shows its final stretch rather than an empty chart. Total return is a
  delta, so its line keeps the gain/loss segment colors. (A third view, "Growth %", time-weighted
  growth since inception, was removed along with its tiles and column; that kind of analysis is
  left to a future backtesting module.) Market value is a level, so it's drawn in
  `--text`, because forest and oxblood mean gains and losses only, and gold is kept for controls.
  The buttons are in the template, not built by the script: one macro,
  `partials/_returns_chart.html`, shared by the three chart pages, with the frame, island and
  scripts, so the pages can't drift apart (it went in with LY-6, which would have made a third
  copy). Each page keeps its own error and empty states around it. The buttons ship `hidden`, because without JS
  they'd do nothing, and the script reveals them. Building them in JS would also put their classes
  outside `test_templates.py`'s template/CSS class check. Only the first draw animates: morphing
  one range into another, with a different point count, draws stray lines. Tooltip and y-axis
  labels use a small formatter that mirrors `formatting.py`'s `money`/`signed_money`, since RT-4
  one copy for every chart, `chart_theme.js`'s `formatEur`. It's still two copies of one
  convention, Python's and JS's, and a change to it must touch both. What ties them together is
  one set of cases, `tests/js/format_cases.json`, which `test_format_cases.py` checks
  `formatting.py` against and `tests/js/chart_theme.test.mjs` checks `formatEur` and
  `formatPct` against. They can still differ on a float just below a tie in binary (1.005),
  which `formatting.py` rounds up through `str()`. A chart's euros come from Decimals at whole
  cents, so none sits there.
  Since UX-5 the buttons are the segmented control below.
- **Every view switch is one segmented control (UX-5).** Period, window, series and sort
  switches had been `.btn-ghost` text, underlined like links, the selected one only losing its
  underline. They read as links in prose, not as a control. `partials/_segmented.html` now
  draws them all as one bordered row of options:
  - *Two macros, one look.* `segmented_links` for the switches the server answers (Labs' growth
    period and comparison window, Risk's ex-ante window and ranking order): plain links, so
    they work without JS as before, the current one `aria-current="true"`. It takes the routes'
    existing `{value: url}` link dicts unchanged. `segmented_buttons` for the returns chart's
    client-side view and range: `aria-pressed`, flipped by `portfolio_chart.js`, which needed no
    change.
  - *A labelled `role="group"`, not a `<nav>`.* A view switch isn't site navigation, and `/risk`
    would otherwise gain a landmark per switch.
  - *The selected state doesn't rest on colour.* A filled option, bold, with a gold bar along its
    foot: the mark the site nav gives `aria-current`. Gold stays a control colour, never gain or
    loss. Periods and windows are set in mono, like every number.
  - *It wraps rather than overflow.* Labs' seven growth periods must fit a 360px phone.
  - *Not the header's theme switch*, which UX-4 moves into the account menu; it may adopt the
    buttons variant there. UX-10 adds its `hx-*` attributes and section anchor in the
    `segmented_links` macro, so every server-answered switch gets them at once.
- **The chart's height comes from a `.chart-frame` around the canvas, not from its width (LY-3).**
  Chart.js's default 2:1 aspect ratio ties height to width: about 150px at phone width, and about
  775px once a chart runs the full content width. `portfolio_chart.js` turns that off
  (`maintainAspectRatio: false`) and the frame sets the height: `aspect-ratio: 2 / 1` of the
  frame's own width, held between 280px and 480px. On the 880px card of the time that was the
  height the chart always had (408px). The roadmap first asked for a `clamp()` on the viewport width; the frame's
  width was chosen instead, because from LY-4 a chart in a column is much narrower than the window,
  and a viewport-based height would put a 420px-wide chart at the 480px cap. Chart.js sizes the
  canvas from its parent, so the frame is `position: relative` and holds only the canvas. **Sharp
  edge:** the frame needs its explicit `width: 100%`. Left `auto`, `aspect-ratio` carries the
  bounds across to the width: `min-height: 280px` became a 560px minimum width and every phone
  page with a chart scrolled sideways, and `max-height` capped `/portfolio`'s chart at 960px wide
  inside a 1008px card. A layout that wants another height overrides `aspect-ratio` and the
  bounds on the frame, and moves `review_pages.py`'s `CHART_HEIGHT` with them; `.split` does
  (LY-4, below). At about 420px wide (a `.split` column's minimum) and at phone width, the x-axis
  ticks thin out on their own (`autoSkipPadding`) and the view and range buttons wrap, so neither
  needed changing.
- **Theme (UI-3): a cookie, applied on the server.** The choice (`light` / `dark` / `system`,
  default `system`) is stored in a `stakehold_theme` cookie, set by `POST /theme`
  (`api/theme.py`). A Jinja2Templates context processor (`theme_context`, registered in
  `app.py`) gives every template a `theme`, including pages rendered outside `routes.py` such as
  the 403 page. `base.html` renders `data-theme="light|dark"` on `<html>` from it, or no
  attribute for `system`. This is server-side because the alternative, localStorage read by a
  script, would have to run before first paint to avoid a flash of the wrong theme. That would
  mean an inline `<script>` in `<head>`, which `script-src 'self'` forbids. A same-origin
  `defer` script would run too late. The cookie is `HttpOnly`: only the server reads it, and JS
  learns the theme from the attribute or the htmx trigger below.
  - *CSS*: dark applies on `:root[data-theme="dark"]` (a manual choice) and on
    `:root:not([data-theme="light"])` inside `@media (prefers-color-scheme: dark)` (no manual
    choice, OS dark). CSS can't share one declaration block between an attribute selector and a
    media query, so the dark aliases are written twice; `test_templates.py` asserts the two
    copies are identical, and that every color alias the light block sets is re-pointed.
    `color-scheme` is set alongside (`light dark` by default, one scheme per choice) so native
    controls, scrollbars and the date picker follow. Rejected: CSS `light-dark()`, which would
    need one block only. `getPropertyValue` returns an alias as the unresolved
    `light-dark(...)` text, so the chart couldn't read its colors. It's also only Baseline since
    2024.
  - *Logo*: both `logo-stone.svg` and `logo-gold.svg` are in the header (in the card on login
    and signup, UI-12), and CSS shows one,
    using the same selectors as the dark blocks. A server-chosen `<img>` plus `<picture>` for
    `system` would also need JS to rebuild the element after an in-place switch. The cost is one
    extra small SVG download per page. The hidden image is `display: none`, so screen readers
    skip it.
  - *Toggle*: a form with three submit buttons (`name="theme"`), the current one marked
    `aria-pressed="true"`. Logged in, it sits in the header's account menu (UX-4, below);
    logged out (login, signup, an anonymous 404), it sits bare in the header, since there is no
    user to name a menu after. One `theme_toggle()` macro in `base.html` renders both. It's
    shown on every page rendered with a CSRF token; the 403 page has no token, so no toggle. Without JS it posts and gets a 303 back to
    the page it came from (`next`, the current path and query). With htmx (`hx-swap="none"`)
    the route answers `200` with `HX-Trigger: {"stakehold:theme": "<value>"}`, and
    `static/theme.js` sets the attribute and `aria-pressed`, then fires
    `stakehold:themechange` for the chart.
  - *`next` is a redirect target*, so `theme.safe_next` only accepts a same-site path. It refuses
    `//host`, `/\host`, a scheme, and any control character or non-ASCII. Browsers strip tabs
    and newlines, so `/\t/host` would otherwise become `//host`. Anything refused redirects to
    `/`. Known sharp edge: on a page re-rendered after a failed POST (a form error), `next` is
    the POST's own URL, so the no-JS toggle redirects to that route's GET. For
    `/transactions/new` and `/transactions/import`, the account is lost from the query and the
    GET answers 422. The htmx path doesn't navigate, so it's unaffected.
- **Page width: one content width, three tiers, set per card (LY-2, LY-7).**
  - *Content width*: `--content-max` is the content's own width, 1600px, with the side gutter
    outside it. Up to 1600px the content grows with the window; beyond it, it centres (about
    160px each side on a 1920px screen). It used to be 1120px *including* the page's padding,
    and the header padded 32px against the page's 24px, each in its own 1120px box, so on a wide
    screen the logo sat about 110px left of the cards. Now `.site-header-inner` and `.page` both
    take `width: min(100% - 2 * var(--gutter), var(--content-max))`, and the logo is on the
    content edge at every width.
  - *Gutter*: `--gutter: clamp(24px, 3vw, 48px)`, so a laptop gets more than 24px but the table
    doesn't lose much width to it. At phone width both the header and the page set it to 12px.
    That's a custom property on those two elements, not a second `:root`, because
    `test_templates.py` holds `:root` to one declaration block for the theme aliases.
  - *Tiers*: narrow (`.card-narrow`, 380px: auth, errors, the first-run card), form (`.card`,
    560px) and full (`.card-wide`, `max-width: none`, the content width). The account header,
    as-of line and tiles are always the content width. Full is the page's default, and a card
    opts into it: a full-width table sits in a `.card-wide` card, and form and narrow cards keep
    their own width on the same page. In a `.split` column a form card fills its column (Labs'
    editor, UX-8; the form pages' `.split-form-card`, UX-11) and keeps the 560px cap only when
    stacked.
  - *No per-page switch (LY-7)*: from LY-2 to LY-6 a page opted into full width through
    `base.html`'s `page_width` block, which added `page-full` to `<main>` and lifted a
    `--page-wide` variable from its 880px default, the old single column. That kept the holdings
    pages and Overview on 880px until their two-column layouts landed, rather than turning them
    into long stacked pages with a 1600px chart. Once every data page had opted in, the switch
    had nothing left to switch, and the one thing still on 880px was the account header on the
    form pages (Add, Import, the two delete confirmations), whose sub-nav moved when the visitor
    went between those tabs and Holdings or Transactions. The variable, the class and the block
    went, and the header is the content width on every account page.
  - *Form cards under the account header start at its left edge*: `.page` is a centred flex
    column, so a 560px card under a 1600px header would float in the middle of the page, under
    nothing. `.account-header ~ .card` aligns it to the start instead. It's a sibling selector,
    so it reaches only cards placed directly after the header; `test_responsive_a11y.py` checks
    the form templates still do. Full-width cards fill the row, so the rule changes nothing
    on Holdings or Transactions, and pages without an account header (auth, errors) stay
    centred. Add transaction's card is in a `.split` beside its recent transactions (UX-11); the
    split fills the row, so it starts at the header's edge without the rule. *Rejected:* the card centred under the full-width header,
    and a narrower header tier for the form pages, which would have kept 880px alive.
  - *Breakpoints* are listed once, by name, in a comment by `--content-max`, because a custom
    property can't be used in `@media`; each media query's comment cites the name.
  - *Transactions* gets the spare width in its text columns: above the stack breakpoint the
    figures, date and Delete cells ask for `width: 1%`, which in an auto-layout table means "only
    your content's width". The broker reference now shows whole; only a stacked row still cuts it at 24ch.
    With a 36-character UUID the table is about 1020px, so it fits its card from a window of
    about 1150px. Between the stack breakpoint and that, the nine columns don't fit, so the table scrolls in a focusable
    `.table-scroll` region, as `/portfolio`'s does. **Sharp edge, fixed here:** `.table-scroll`
    is `position: relative`. Without it, the visually-hidden "Actions" header, which is
    absolutely positioned, took the page as its containing block, escaped the box's clipping,
    and still scrolled the page sideways at 768px.
- **Page grids (LY-4 to LY-6, UX-11, PD-25)** have their own file, [`layout-ui.md`](layout-ui.md):
  the `.split` rows, how each breakpoint was measured, and why they are container queries.
- **App shell (UI-4): the current page is marked on the server, and the account pages share one
  header.** Each route passes `nav_active` (`overview` / `portfolio` / `labs` / `risk` / `accounts` / `tickers` / `admin`) and, on the four
  account-scoped pages, `account_nav_active` (`holdings` / `transactions` / `add` / `import`). The templates turn these into `aria-current="page"`, and `web.css` styles
  that attribute rather than a class. The mark a screen reader announces and the one a sighted
  visitor sees therefore come from one source and can't disagree, and no script works out "where
  am I" from the URL. `partials/_account_header.html` (label, broker, sub-nav, switcher) is fed by
  `routes._account_header_context`, one `list_accounts` call. The same call answers "is this the
  visitor's account?": `/transactions/new` and `/transactions/import` used to render a form for
  any `?account=` label and leave `portfolio` to reject the write. They now 404 up front
  (`account_not_found.html`, shared with `/accounts/holdings`). The 404 happens only when the list loaded
  and the label isn't in it. If `portfolio` can't be reached, the page renders with a label-only
  header and no switcher, because an outage must not tell the visitor a real account doesn't
  exist. POST routes load the header lazily (`extra_context_loader`), so only a full-page error
  re-render pays for that call, never a successful write. The Risk sub-pages (UX-6) share
  `partials/_risk_header.html` the same way: `risk_nav_active` marks the current sub-page, and
  `.risk-subnav` takes the account sub-nav's styles. See [`risk-ui.md`](risk-ui.md).
  Portfolio's sub-pages (CT-4) get the same treatment: `partials/_portfolio_subnav.html` lists
  Holdings (`/portfolio`) and Contributions (`/portfolio/contributions`), `portfolio_nav_active`
  (`holdings` / `contributions`) marks the current one, and `.portfolio-subnav` takes the same
  styles. Contributions is a tab under Portfolio, not a seventh section, because the site nav is
  laid out and tested for six links on one row at 360px (below). The sub-nav renders nothing
  while it has one tab, since a lone tab says nothing. CT-4 shipped it that way, so no tab
  pointed at a page that didn't exist yet (the mistake the Transactions link made, below).
  CT-5 added Contributions' entry to `api/portfolio.py`'s `_SUBPAGES` with its page. It sits above the as-of line and is left off the
  first-run Welcome card, where neither tab has anything to show. Unlike Risk's, which sit inside
  its card, these tabs head full-width cards, as the account header does. So they take its width
  and spacing: without `width: 100%`, `.page`'s centring put them mid-page, and with no gap their
  underline touched the Holdings card.
- **Site header (UX-4): six sections in the nav, the rest in an account menu.** The header
  had grown to seven nav links, the user's name, Log out and the three theme buttons on one
  row. The main nav now holds only the sections: Overview, Portfolio, Labs, Risk, Accounts and
  Tickers. Admin, Settings, the theme switch and Log out sit in a menu opened from the user's name.
  - *Admin left the nav*: only admins see it, and it's a tool rather than a section of the
    user's portfolio. On an admin page the menu's Admin link carries `aria-current="page"` and
    no nav link does.
  - *Settings joined it (PD-26)*, for every user, above the theme switch: like the theme, it's
    about the user's own account, not a section of the portfolio. It carries `aria-current` on
    `/settings/pedro` the way Admin does.
  - *A `<details>`, not a scripted dropdown*: it opens and closes without JS, and the browser
    exposes its expanded state. Its contents are ordinary links and forms, so it takes no ARIA
    `menu` roles, which promise arrow-key navigation that a disclosure doesn't need.
  - *`static/account_menu.js` adds the other ways out*: Escape (focus returns to the name), a
    click outside, and focus leaving the menu. A click inside, such as a theme button, leaves
    it open, so the theme change shows in place.
  - *The panel floats*, right-aligned under the name and capped at the viewport less the
    gutters, so opening it neither makes the header taller nor pushes a phone-width page
    sideways. At phone width the mark and the name share the first row and the six sections
    fill the second, spread with `space-between` to fit one line at 360px.
- **The Contributions page (CT-5) shows every amount in neutral ink.** A deposit isn't a gain
  and a withdrawal isn't a loss, and `--gain`/`--loss` mean exactly those (the charter's
  palette). So the list's signed amounts use `signed_money` in plain mono, never `delta()`,
  and the source is the transactions log's neutral `.badge`. A unit test checks the page has
  no gain or loss class. The list is newest first, like the transactions log, because the
  question it answers is "what did I put in lately". The chart (CT-6) shows the whole history.
  Every contribution is listed with no paging: there are a few a month at most, against a
  trade log's many. The tiles are portfolio's summary. "Months with a contribution" is shown as
  N of M months covered, since N alone doesn't say how regular that is. When an account has
  no cash ledger, its figures are buys less sells, which can count reinvested dividends as new
  money. A muted one-line note above the list names those accounts and says the cash ledger
  fixes it. It isn't a banner, because nothing failed. Without accounts the page shows the
  sub-nav and "No contributions yet", not the first-run card, which `/portfolio` already shows.
- **The Contributions chart (CT-6) is ink bars and an ink line on two axes that share zero.**
  Each month's net is a bar and the running total a line, drawn by
  `static/contributions_chart.js` from `contributions_view.py`'s data island:
  - *Ink only*, for CT-5's reason. Deposit bars are `--text` at 35%, a withdrawal bar
    (below zero) `--text-muted` at 25%, and the line solid `--text`, so it reads first. Gold
    stays a control colour.
  - *Two y-axes*: a running total quickly dwarfs any one month, so on one axis the bars would
    flatten to nothing. The two axes are forced to put zero at the same height. Otherwise
    Chart.js puts the line's zero at the foot while the bars' zero sits mid-chart whenever a
    month is negative, and a positive total is drawn below the bars' zero line. Each axis keeps
    its own scale; the one with less room below zero is stretched down. Its stretched bound is
    no round number, so the bounds get no tick label, and a total that never went negative
    shows no negative labels.
  - *The key is a sentence above the chart*, naming the bars and the line and their axes. Chart.js's
    legend stays off, as on every chart here, and the two tints are too close to carry
    meaning alone.
  - *Months are a category axis* of ISO `YYYY-MM` labels, as the returns chart does with
    days, so no date adapter is vendored. Portfolio sends every month from the first
    contribution, empty ones included, so a gap is an empty slot.
  - *The running total is summed in Decimal* in the view, then sent as floats, so the line ends
    on the total tile's figure to the cent.
  - The tooltip and tick formatter was a third copy of `formatting.py`'s money convention. Since
    RT-4 it's `chart_theme.js`'s `formatEur`, and the zero alignment is its
    `zeroAlignedRanges`, both under the JS unit tests.
- **`/portfolio`'s per-account breakdown is a row of its own under each holding, opened from
  the ticker (PF-4).** One cell spans the table and holds a small table of the accounts. A row of
  its own, rather than a `<details>` in the ticker cell, gives the accounts the table's full
  width on desktop; at phone width the main row stacks as the per-account table does, the
  breakdown cell drops the stacked "label  figure" layout, and its inner table stacks too, one
  block per account. Every holding has one, single-account ones included, since it says which
  account holds it and links to that account's holdings. It used to be a `<details>` in that row,
  opened with no script, but its "In N accounts" summary repeated under every holding and cost a
  line each. The ticker is now a button (`aria-expanded`, `aria-controls` naming the row) and
  `holdings_breakdown.js` toggles the row's `hidden`: a control in one row can't open a
  `<details>` in another without script. The button ships `disabled` and every row open, so
  without JS each breakdown is shown and no button does nothing, the password toggle's
  convention. A CSS `:target` link was rejected: one open at a time, no way to close it, a scroll
  jump and no expanded state. The holding and breakdown drop the rule between them only while
  the breakdown is open (`:has()`), so a closed one leaves each holding its own rule. Native
  figures sit on a muted line under the EUR ones and only off EUR, where they'd repeat the EUR
  figure; a ticker recorded in different currencies reads "Mixed currencies" there, and the
  breakdown shows each account's own. Weight is over priced holdings only, the per-account
  page's rule: a holding waiting for prices isn't counted as worth zero. With PF-6's Growth %
  the table had ten columns, about 875px wide even with the transactions table's tighter cells
  and 13px figures, more than the 880px card holds inside its padding. Growth % has since been
  removed, leaving nine, but nine already overflowed before PF-6 (below), so the layout stays. So `/portfolio` takes the
  full content width (since LY-2; before it, `.content-wide` on its as-of line, tiles and
  cards), and the table sits in a focusable `.table-scroll` region. Stacked,
  between about 600px, where it stacks, and about 1000px, where it fits a full-width card, it
  scrolls in its box. In two columns (LY-4, from a 1480px window) its column never goes below the
  table's width, so the box is only a scroller below 1000px. Before that box, PF-4's nine columns already made the whole page
  scroll sideways at tablet widths, which `review_pages.py`, checking sideways scroll at phone width only at the time, didn't see
  (it checks every width since LY-1). Adding Portfolio made five nav links for an admin, so the phone nav's gap tightened
  and it wraps rather than scrolls on anything narrower than 360px.
- **The account switcher is a plain GET form, with no htmx enhancement.** The form submits
  `?account=` back to the current path, so switching keeps the visitor on Holdings,
  Transactions, Add or Import. An htmx `hx-get` swapping the response into `<body>` was planned and rejected. htmx
  1.9 does take a full document's `<body>` and update the title, but page scripts that start on
  `DOMContentLoaded` (`portfolio_chart.js`) never run after a swap, so `/accounts/holdings` would lose its
  chart. A full navigation is also what an account switch is: every figure on the page changes.
  The cost is a visible "Switch" button, since the form can't submit on `change` without a script.
  The Transactions sub-nav link shipped ahead of its page (UI-4) and 404ed until UI-8 built
  `GET /transactions`.
- **The manual-entry form shows only the fields a type uses, and the mapping lives on the
  server (UI-9).** `routes.py`'s `_FIELD_TYPES` / `_FIELD_REQUIRED_FOR` say which types each
  type-dependent field applies to and requires. They mirror `portfolio`'s `validate()` and
  `_manual_amount`, with a comment there, the same way `_TRANSACTION_TYPES` mirrors its type
  list. The template renders them as `data-types` / `data-required-for` attributes, and
  `static/transaction_form.js` only reads them, so the mapping isn't duplicated in JS. A hidden
  field's controls are *disabled*, not cleared: a disabled control isn't submitted, and a value
  typed before a type switch comes back on the way back. The server renders the form with no
  field hidden and no type-dependent `required`, so without JS it is today's form, and
  `portfolio`'s validation stays the only gate either way. The amount is hidden for BUY/SELL,
  because `portfolio` derives it and accepts a typed one only if it matches. The reference is
  prefilled with a fresh `manual-<uuid4>` per render. It's the idempotency key, so a
  double-submitted form saves once, and it stays editable for a known broker reference. The
  date defaults to now (UTC) through a `_utcnow()` seam for tests. Currency suggestions on the add and edit forms come
  from data-store's enabled currency codes through portfolio. If the lookup fails, the field
  stays editable with an empty suggestions list.
- **An edit is the add form, prefilled, on a page of its own (TA-1).** The fields live in
  `partials/_transaction_fields.html`, which both `transactions_new.html` and
  `transaction_edit.html` include, so the two forms can't drift and `transaction_form.js` works
  on both unchanged (it applies the chosen type and currency on load). The partial is driven by a
  `values` dict and a `reference_editable` flag. On the edit page the reference is shown
  read-only: it's the row's key, so changing it would be a different transaction. A BUY/SELL's
  amount is left blank, so `portfolio` derives it again. Prefilled, it would stop matching price ×
  quantity + fees as soon as either changed, and the edit would be refused. An instrument left as
  it was goes back with the kind it was recorded with: the hidden
  `original_instrument_identifier(_kind)` fields carry it, and the hint under the field says so
  for an imported ISIN or SYMBOL. A changed one is sent as a ticker, as on the add form. An error
  re-renders the page with what was typed, not the stored row. After a save the log says
  "Transaction updated." with the rebuild outcome, "Nothing changed." when the edit matched the
  row, or "Nothing saved." when the row was deleted meanwhile (`?edited=1|0|gone`). The Edit link
  sits beside Delete in the row's action cell, and both are outlined ghost buttons. *Rejected:
  editing inline in the table row*: nine columns and type-dependent fields don't fit a row, and
  it would need a second copy of the form's rules in JS.
- **A delete is confirmed in a native `<dialog>`, with a confirmation page behind it.** Each row
  of the transaction log has a Delete link to `GET /transactions/delete`, and each account on
  the accounts list one to `GET /accounts/delete`: a full page with what is about to go, the
  warning and the form. Without JS that page is the whole flow.
  `static/confirm_dialog.js` intercepts a plain click on any `[data-confirm]` link and opens the
  dialog the link names instead: it copies the link's query string into the dialog form's hidden
  fields (the page's form posts the same names, so there is no second mapping to keep in step)
  and the link's `data-confirm-summary` into the summary line as text, since it comes from broker
  data. A modified click still opens the page in a new tab. One dialog per page
  (`partials/_delete_dialog.html`), not one per row, and every word of it is in the template.
  The native dialog gives the modal behaviour without code: focus stays inside it, Esc closes it,
  and the page behind is inert. Cancel is a `formmethod="dialog"` button, which closes it and
  posts nothing; the script only returns focus to the link that opened it and disables the
  confirm button while the delete posts. Cancel comes first and takes the focus on open, so an
  Enter pressed out of habit doesn't delete. The copy follows chapter IV: "Delete this
  transaction?" (or account), "This can't be undone." and what happens next, then "Delete
  permanently" and "Cancel". An account's summary is a sentence, "This deletes ‹label› and its N
  transactions.", so the visitor sees the size of what goes before confirming. The accounts list
  counts each account's transactions to say so (`transaction_counts.py`); a count that couldn't
  be loaded is worded "every transaction in it", never as zero. *Rejected: a summary with no
  count*, cheaper but the one figure that tells a visitor they clicked the wrong account. Ink only: the confirm button is `.btn-secondary`, never the gold `.btn-primary`
  (gold means "act here", chapter II) and never oxblood (a loss); the warning is the existing
  `banner("warning")`, and the backdrop is the dark page color (`--backdrop`) in both themes. The
  transaction's Delete link sits in its own narrow last column with no stacked label at phone
  width, since it names its row for screen readers itself; an account's is a plain link after
  Import, so the outlined buttons stay the row's everyday actions. *Rejected: a `confirm()` prompt*, which can't be
  styled or worded beyond one string and is suppressed by some browsers, and *a delete button
  per row posting straight away*, which is one slip from a loss that can't be undone.
- **Copy** has its own file, [`copy-ui.md`](copy-ui.md): the glossary, and the rules for
  intros and notes.
- **Ticker names (UX-1): a tooltip that is also text.** A bare `VWCE.DE` doesn't tell everyone
  what it is. The `ticker` macro (`partials/_ticker.html`) takes the page's name map from
  `ticker_names.load_names`. The name sits in the markup after the ticker, clipped like
  `.visually-hidden` until shown, so a screen reader reads "VWCE.DE, Vanguard FTSE All-World"
  without opening anything.
  - **Opening it.** It opens on hover and on `:focus`, not `:focus-visible`: a tap focuses the
    ticker without matching `:focus-visible`, and the tap is how touch opens it. The focus ring
    stays on `:focus-visible`. `ticker_tooltip.js` lets Escape close it in place (WCAG 1.4.13);
    without JS, moving away closes it.
  - **No name.** A ticker without one (untracked, ISIN-only, or the lookup failed) is plain mono
    text, with no tab stop and no empty tooltip.
  - **Inside a link, button or label.** `focusable=false` drops the ticker's own tab stop there,
    since a nested one is invalid. The host's hover and focus open the tooltip instead. Focus
    is `:focus-within` on the host: a label's focus is on the box inside it, never on the label
    (UX-3).
  - **Positioning.** Most ticker tables sit in a `.table-scroll` box, which clips anything
    absolutely positioned inside it. So the open tooltip is `position: fixed`, anchored to its
    ticker with CSS anchor positioning (Baseline since January 2026), and flips to whichever
    side keeps it on screen. It is out of flow, so it never widens a column. Only the open
    ticker carries the anchor name; one name shared by every ticker would anchor each tooltip
    to the last one. The tooltip uses the page colour (`--surface`), so it stands off the card
    its ticker sits on.
  - *Rejected: `title` tooltips*, for the glossary's reasons. *Rejected: a plain absolute
    tooltip*, clipped by `.table-scroll`.
  - *Known costs:*
    - Every named ticker is a tab stop.
    - A browser without anchor positioning falls back to the absolute tooltip, which those
      boxes clip.
    - With one ticker hovered and another focused, only one tooltip anchors correctly.
  - **Where it applies (UX-2).** Every ticker a page prints in a table, a sentence or a heading:
    holdings, transactions (a `TICKER` identifier only; an ISIN or broker symbol has no tracked
    name), Labs and Risk.
    - *Already named, left alone:* the Tickers list (its own Name column), and Risk's ranking
      rows and their "Left out" list, which print the candidate's name beside it.
    - *Not named:* a fund constituent such as `AAPL` inside an ETF. Only tracked tickers have a
      `display_name`; look-through data has a constituent's name, but nothing reads it for this.
    - *A sentence that repeats a ticker* names it at its first mention only, as in the regime
      notes, since each named ticker is a tab stop. That kept /risk's tab walk in reach of
      `review_pages.py`, whose cap went from 120 to 200 stops all the same.
    - `aria-label`s keep the bare ticker: markup can't go in an attribute.
  - **In charts (UX-3).** A canvas can't hold the macro, so a chart is named around it and in
    its tooltip. The Labs growth chart's "Assets on the chart" labels use the macro and its
    tooltip prints `TICKER — Name` (`labs-ui.md`). Risk's rolling correlation names its pair
    in the note and the selects above the chart (`risk-ui.md`). The drawdown chart and the
    rolling volatility and Sharpe charts draw the mix or the portfolio, so they name no ticker.
  - **Pickers (UX-2).** A `<datalist>` option can't hold the tooltip, so `ticker_option` puts the
    name in its `label`: `VWCE.DE — Vanguard FTSE All-World`. The value stays the bare ticker,
    so that is what the form submits. The label repeats the ticker because Firefox shows only the
    label, while Chromium and Safari show the value beside it. *Known cost:* Chromium shows the
    ticker twice. Used by the Labs and Risk benchmark fields, the Labs mix inputs and the Risk
    what-if candidate; the new-transaction and admin-mapping pickers stay bare.
- **Secondary detail folds (UX-7): `partials/_fold.html`.** A page region carries one idea:
  its headline figures stay open, and what qualifies them (rolling charts, market regimes,
  marker legends, "Left out" and "Not ranked" lists) sits in a `<details class="fold">` whose
  summary is one line naming what is inside. Decisions (agreed):
  - *The heading stays outside the fold, above it.* A summary is a button to a screen reader,
    which flattens a heading inside it, so heading navigation would lose the block. The
    summary then needs only the rest: the count, "2 holdings", or what the block shows,
    "Rolling volatility and Sharpe · 1-year window". *Known cost:* one more line per block
    than a summary that is the heading. A legend has no heading, so its summary names it:
    "What the markers mean · 3 notes".
  - *A count where there is one*, in mono, singular for one (`unit` is a pair).
  - *An empty block isn't folded.* "No rolling point yet" is already one line; a fold would
    only add a click.
  - *Open when the reader just chose it, decided on the server.* A fold renders `open` when the
    request shows the reader asked for what is inside: the Risk correlation pair, the Labs risk
    window (UX-8's `_risk_open`). No JS. Any other `#anchor` into a block lands on its heading
    and closed summary, since every block's id stays on its wrapper outside the fold.
    *Rejected: opening a fold from the URL fragment in a script*, one more file to keep in step
    with the ids for a link only old bookmarks use.
  - *A chart in a closed fold is drawn when the fold first opens* (`risk_rolling_chart.js`). A
    closed `<details>` gives its canvas no box to size from, and the first animation would play
    unseen. `review_pages.py` skips the size check for a canvas still in a closed fold, and its
    `open_folds` states open every fold the way a reader would.
  - *One look.* `.fold` styles every fold's summary: the Risk blocks', the regime groups nested
    in theirs, and the Labs risk section's. Concentration's "Show N more" folds keep their
    muted look: they lengthen a table, and are not detail.
- **Labs (LB-6 to LB-10, RK-9)** has its own file, [`labs-ui.md`](labs-ui.md): the period
  table, the mix form, the growth chart, and the risk panel and drawdown chart.
- **Macro (MC-3)** has its own file, [`macro-ui.md`](macro-ui.md): the snapshot
  tiles and their direction rule (MC-7), the charted series, the ink-and-dash encoding, the 2% line and the client-side region and range switches.
- **Pedro's chat panel (PD-24, built in PD-25)** has its own file, [`chat-ui.md`](chat-ui.md):
  placement, states, transport, no-JS, accessibility and rendering.
- **Display formatting (UI-5) is one fixed convention, applied by Jinja filters from a pure
  module.** `formatting.py` defines `money`, `signed_money`, `qty`, `pct` and `date` (plus UI-6's
  `share`, an unsigned percentage for weights, and `delta_class`), registered on
  the templates environment in `app.py`'s lifespan. Templates never round or append units
  themselves. The convention: English digit grouping (`€1,234.50`), a `€` prefix because every
  aggregated figure `portfolio` returns is EUR, a true minus sign (U+2212) instead of a hyphen,
  `pct` taking a fraction (`0.0184` → `+1.84%`), and ISO dates (`2026-10-06`, the format the admin
  mappings page already used, and unambiguous whatever the reader's locale). Rounding is half-up on
  the `Decimal`, not Python's default banker's rounding, since a displayed cent should round the
  way a reader expects. The sign is chosen *after* rounding, so a value that rounds to zero shows
  no sign: a zero delta is neither a gain nor a loss, and `−€0.00` would be noise. `qty` trims
  trailing zeros but never falls into scientific notation (`Decimal.normalize()` alone renders 100
  as `1E+2`). Every filter renders `—` for `None`. Locale switching is out of scope; if it's ever
  needed, Babel would replace the bodies of these functions and nothing else. The module has
  no Jinja or FastAPI import so it can be tested on its own, and so that `portfolio_chart.js` has
  a single, readable reference for the rules it mirrors (UI-6). `delta_class` returns `gain` /
  `loss` / nothing from the sign a figure *displays* with, after the same rounding as
  `signed_money` or `pct`. A delta's color therefore can't disagree with its printed sign: `-0.004`
  prints `€0.00` and is uncolored, where a `>= 0` test in the template would have colored it a gain.
  UI-8 added `native_money(value, currency, places=2)` for a transaction's own figures, which
  aren't EUR: the currency code follows the number (`−1,503.50 USD`), and the sign is `money`'s
  (`−` only) because it's a cash-flow direction, not a delta. Prices use `places=4` and trim
  zeros past the second decimal (`112.34 USD`, `0.1235 USD`). RK-9 added the risk figures'
  `pct1`, `signed_pct1` and `ratio` (spec §10; see [`labs-ui.md`](labs-ui.md)). `/risk` (RK-12)
  uses the same three, so a measure reads the same on both pages. RK-20 added the what-if's
  changes: `signed_points1` (`−0.2 pts`: a change of a percentage, which `−0.2%` would make
  read as a relative one) and `signed_ratio` (`+0.09`). Both are signed, as a delta is, but
  never coloured, since neither is a gain or a loss.
- **Risk (RK-12, RK-14, RK-18, RK-20, RK-23, RK-25, RK-28, RK-29)** has its own file,
  [`risk-ui.md`](risk-ui.md): the section tables, the heatmap, the concentration tables, the
  rolling charts, the regime tables, the what-if and the candidate ranking.
- **Section switches swap their own section (UX-10).** Labs' growth period and comparison
  window, Risk's ex-ante window and Exclude/Include links, and the ranking's order used to reload
  the page and put the reader back at the top.
  - *Still links.* Each `href` ends with its section's `#anchor`, so without JS a click reloads
    onto the section. With htmx, the same link fetches its URL into its region
    (`partials/_segmented.html`'s `swap_attrs`: `hx-target`/`hx-select` the region,
    `outerHTML show:none`, `hx-push-url` the `href`). `hx-get` leaves out the anchor: htmx 1.9
    scrolls to a request URL's anchor after swapping, the jump this avoids.
  - *The server sends only the region.* A region is an element with an id and
    `data-swap-region`. A route renders a `*_swap.html` template for an htmx request whose
    `HX-Target` is one of its regions (`api/htmx.swap_target`). Anything else gets the full page,
    a history restore included. The route's work is the same; the response varies on
    `HX-Request` and `HX-Target`.
  - *Nothing else goes stale.* Other elements carry the same query: the other switch, a form's
    hidden inputs (`partials/_kept.html`) and Risk's sub-nav. A swap response sends each again
    with `hx-swap-oob`, server-rendered. *Rejected: JS rewriting the links*, which would copy the
    server's URL rules into JS, and *the full page with `hx-select-oob`*, which sends every byte
    for a section.
  - *No script inside a region.* htmx runs the scripts in what it swaps in, so the chart scripts
    load at the foot of the page. `chart_theme.js`'s `mount` draws on load and again for each
    swapped-in region. A theme listener drops itself once its canvas is gone.
  - *Focus, announcement, busy state* (`static/section_swap.js`).
    - Focus returns to what the reader used, now replaced: the selected option of the same group,
      or the link for the same ticker (Exclude X becomes "Include X again"), else the heading.
    - A polite `#swap-status` in `base.html` reads the region's server-written
      `data-swap-announce` ("Growth over 5Y").
    - While busy, the region is `aria-busy` and dimmed below its heading and switch. A second
      click replaces the request (`hx-sync`); the switch isn't disabled.
    - A failed request keeps the old region and puts the generic banner in its
      `[data-swap-error]` slot (`htmx-error-swap.js`).
  - *Three htmx settings* in `base.html`'s `htmx-config`.
    - `historyCacheSize: 0`: no snapshot of the page in `localStorage`, where its figures would
      outlive logout.
    - `refreshOnHistoryMiss`: Back reloads the previous URL rather than restoring a snapshot with
      blank charts.
    - `attributesToSettle: ["class"]`: htmx would otherwise `setAttribute("style")` on a
      swapped-in canvas, which the CSP blocks.
  - *Scroll anchoring off on regions* (`overflow-anchor: none`). htmx inserts the new region
    before removing the old, and Chrome followed an old node down: 2,800px on the phone ranking.
  - `review_pages.py` checks each swap. Its `*-swap` states assert the scroll, the URL, focus,
    the charts and Back.
