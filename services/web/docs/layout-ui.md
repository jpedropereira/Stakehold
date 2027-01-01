# web page layout UI

The page grids: the `.split` rows that put a page's cards side by side on a wide screen, and how
their breakpoints are measured. Split out of [`ui-architecture.md`](ui-architecture.md) for size
before PD-25, verbatim apart from this header, the container-query entry, and three phrases that
named a breakpoint by its old window width. It is part of the same document, so
`.claude/rules/architecture.md` applies to it: a change to anything described here updates this
file in the same change. The CSS is `static/layout.css`.

## Key decisions

- **The grids switch on the page's width, not the window's: `@container` queries (PD-25).**
  `.page` is an inline-size container (`container-type: inline-size`, in `web.css`), and every
  `.split` width query in `layout.css` is an `@container` query on it.
  - *Why*: Pedro's chat panel docks beside the page on a wide window and takes about 424px from
    it without changing the viewport ([`chat-ui.md`](chat-ui.md), "Sharp edge"). A viewport query
    would keep `/portfolio` in two columns at a 1600px window with about 1080px of page, and its
    table would overflow its column.
  - *The numbers*: each breakpoint is the content width `.page` had at the window breakpoint it
    replaced, the window less two 3vw gutters. `split` is 1391px of content (a 1480px window),
    `split-account` 1165px (1240px), `overview-split` 921px (980px), `labs-split` 1504px
    (1600px) and `form-split` 1034px (1100px). Without the panel and without a classic scrollbar,
    every grid switches at the same window width as before, so the entries below, measured in
    windows, still hold. With a classic scrollbar a grid switches about 15px of window later,
    since the container is measured inside the scrollbar while `vw` gutters aren't; each
    breakpoint already had that slack over its grid's minimum.
  - *Height stays a media query*: a container query can't read the viewport's height, so the
    sticky asides sit in `@media (min-height: 640px)` with the `@container` query inside it.
  - *Rejected*: docking the panel only above every split breakpoint plus the panel (about
    1900px), which most laptops would never reach; and an overlay at every width, which covers
    the figures the user is asking about.
  - `test_layout_container.py` pins the breakpoints and that `layout.css` has no viewport width
    query left.
- **A holdings table and its chart share a row on a wide screen: `.split` (LY-4).** On
  `/portfolio` the as-of line and tiles span the page, and below them a `.split` grid holds the
  Holdings card and the Returns card. Account holdings reuses it with a modifier,
  `.split-account` (LY-5, below), and Overview with another, `.split-overview` (LY-6, after
  this entry). Labs puts its mix editor beside its returns table with `.split-labs` (UX-8,
  breakpoint `labs-split`; its arithmetic is in [`labs-ui.md`](labs-ui.md)): the editor first,
  as the page's main action, and a form card in the narrow column.
  - *Grid, not markup order*: the cards are in the markup in reading order, tiles then table
    then chart, and the grid places the columns. A screen reader or keyboard meets the page in
    the same order at every width, which moving the chart's markup to put it first would
    break.
  - *Breakpoint, measured*: the ten-column table is 875px at its natural width, plus 64px of
    card padding, so the table column's minimum is 940px. The chart's is 420px. With the 24px
    gap that's 1384px of content, a window of about 1473px once the 3vw gutters are taken off;
    the split breakpoint is 1480px, a few pixels of slack. Wider, the spare width splits 3:2:
    at 1920px the columns are about 946px and 630px. Below 1480px the cards stack at full
    width, as before, so a 1280–1440px laptop gets a 1200–1350px table card rather than the old
    880px one. All ten columns stay (agreed requirement). Measured with PF-6's Growth % column,
    since removed: with nine columns the table is narrower, so the breakpoint has more slack than
    stated here (not re-measured). The table's width depends on the data
    (longer figures, a longer ticker); if real data outgrows the 940px minimum, the table
    scrolls in its `.table-scroll` box rather than the page, and `review_pages.py` flags it
    for the fake data.
  - *Stacked column is explicit (sharp edge, fixed here)*: `.split` sets
    `grid-template-columns: minmax(0, 1fr)` even when stacked. Left `auto`, the implicit
    column grew to the card's min-content width, which counts the 875px table inside its
    `.table-scroll` box, and every phone and tablet `/portfolio` page scrolled sideways. As a
    flex item with `width: 100%`, which is what the cards were before, that didn't happen.
  - *Top-aligned, the chart sticky*: opening a holding's breakdown makes the table much taller
    than the chart. Stretching the Returns card to the row would leave a tall empty card, or a
    very tall chart, so both cards align to the top and the Returns card (`.split-aside`) is
    `position: sticky`, staying in view while the table scrolls past. Only in a window at least
    640px tall (the "tall" breakpoint): the card is about 580px at most, and in a shorter window
    a pinned card would hide its own bottom until the table ran out. The site header isn't
    sticky, so the card needs no offset for it.
  - *Chart 4:3 in the column*: the roadmap first said the chart would "stretch to its row",
    which contradicts top alignment. In a 420–630px column, LY-3's 2:1 would make it 210–315px
    tall, so inside `.split` the frame is `aspect-ratio: 4 / 3`, held between 320px and 560px:
    about 470px at 1920px. Still from its own width, as LY-3 chose, never from the viewport or
    the table. `review_pages.py`'s `CHART_HEIGHT` moved to 280–560px to cover both layouts.
  - *Account holdings, `.split-account` (LY-5)*: the account page's table has seven cells, not
    ten, and is 640px at its natural width (measured on the review data, whose "Prices loading"
    row spans four cells), so its column's minimum is 704px with padding. With the gap and the
    chart's 420px that is 1148px of content, a window of about 1221px. The `split-account`
    breakpoint is 1240px: the extra slack covers a classic 15px scrollbar, which `vw` gutters
    count but the content box doesn't (headless Chromium has none, so the review can't see it).
    A 1280px laptop gets two columns, about 708px and 472px; 1920px gets the same 3:2 as
    `/portfolio`. The account header, as-of line and tiles span both columns. The table needs no `.table-scroll` box: stacked, a full-width card fits
    it from well before the stack breakpoint.
    *A modifier, not new values on `.split`*: the container is `split split-account`, and the
    modifier's rules come after `.split`'s, so from `split`, where both apply, its 704px minimum
    wins over `/portfolio`'s 940px. The chart frame's 4:3 and the sticky aside are repeated in
    the modifier's own queries, because a breakpoint can't be a custom property, so each
    breakpoint needs its own query block. Folding the shared declarations into a
    custom-property scheme would have rewritten LY-4's rules, which LY-6 then reused.
    The chart card is 470–580px tall here, so the `tall` breakpoint still holds.
- **Overview's accounts list beside its returns chart: `.split-overview` (LY-6).** Overview
  (`/`) is a full page: the as-of line, tiles and the "Totals leave out" warning span it, and
  below them `.split` holds the Accounts card then the Returns card, accounts first in the
  markup. The chart is `/portfolio`'s, from the same `GET /returns/portfolio` call, made
  alongside the account list, so it needs no portfolio change.
  - *Its own columns and breakpoint*: `/portfolio`'s 940px table minimum and 1480px breakpoint
    would keep a short list stacked on every laptop. The modifier gives the chart the wider
    column (2:3), since it is the page's one figure. The accounts column's minimum keeps an
    account row on one line: 386px for the longest row in the review data, 450px with the card's
    padding. With the chart's 420px and the 24px gap that is 894px of content, a window of
    about 951px, or 967px with a classic 15px scrollbar (as LY-5 found); the "overview-split"
    breakpoint is 980px. Rows wrap (`flex-wrap`), so a longer label or larger figures wrap the
    row, never the page. As with `.split-account`, the modifier's rules come after `.split`'s,
    so they win from `split`, where both apply.
  - *No sticky chart*: the list is shorter than the chart, so `.split-aside` would pin nothing.
    The chart frame is the same 4:3, 320–560px as in `/portfolio`'s column.
  - *Each card owns its failure*: an account-list failure is an error banner inside the
    Accounts card and the chart still draws; a returns failure is a banner inside the Returns
    card and the list and tiles still show. Before LY-6 an account-list failure was a banner
    alone on the page. The first run (the list loaded and empty) is still the narrow welcome
    card alone, with no chart.
- **The Contributions page stays one column (CT-6).** Its chart and list are full-width
  cards under the tiles, with no `.split` grid. The list has four short columns, so it gains
  nothing from sitting beside the chart, and a monthly bar chart is easier to read wide than in
  a column. The chart keeps the default `.chart-frame`, within `review_pages.py`'s bounds.
- **A form beside the list it adds to: `.split-form` (UX-11).** On four pages a form changed a
  list the reader couldn't see while filling it in. Each now shares a row with that list from
  the "form-split" breakpoint (1100px), and stacks below it:
  - *Order is reading order, per page*: the list comes first where it is what the page is for
    and the form changes it: Accounts and Admin mappings, `.split-form`. The form comes first
    where the page is for the form and the list is context: Add transaction and Add a ticker,
    `.split-form-start`. The modifier only mirrors the columns, so a phone stacks the cards in
    the same order a screen reader meets them. Mappings' two tables share one column, and Add a
    ticker's lookup and its result share the other, each in a `.split-form-column`.
  - *Breakpoint, measured*: the list column's minimum is the widest list at its natural width,
    the six-column mappings table, 559px, plus 64px of padding. The form's is 360px; it grows to
    440px before the list takes the rest. With the gap that is 1008px of content, a window of
    about 1088px with 3vw gutters and a classic 15px scrollbar; the breakpoint leaves a few
    pixels more. One breakpoint serves all four pages: the other lists are narrower (an account
    row is 420px and wraps, the recent transactions 407px, the user's tickers 365px).
  - *The form stays in view beside a long list*, as `.split-aside` does, where the list comes
    first, in a window at least 640px tall: the tallest such form, mappings', is about 600px.
    Where the form comes first it is the long column, so nothing is pinned.
  - *The side lists load on their own*: the add pages' lists are new fetches, from existing
    client methods (`list_transactions`, `list_tracked_tickers`), and each failure is a notice
    in the list's card with the form still working. Add transaction shows the account's 10
    newest transactions: date, type, instrument (named, UX-2) and amount, no Delete, and a link
    to the Transactions tab. Add a ticker shows the tickers the viewer added, admins included:
    an admin's `/tickers` lists every ticker, but beside the form only their own adds are
    context, and the default list would bury them. A full-page error re-render loads the list
    too, lazily, so a success never pays for it.
  - *After an add, the new row is beside the form*: Add transaction already redirected back to
    itself. Add a ticker redirected to `/tickers`; it now redirects back to `/tickers/new` with
    `added=` or `already=`, and that page shows the banner `/tickers` showed.
  - *Two stylesheets*: the `.split` rules moved from `web.css`, then about 62.7KB, into
    `layout.css`, so neither nears the repo's 64KB limit. `layout.css` is linked after
    `web.css`: its grid columns lift `.card`'s width cap, so it has to win the cascade. The
    breakpoint names are still listed in one place, by `--content-max` in `web.css`. The
    template tests read both files.
