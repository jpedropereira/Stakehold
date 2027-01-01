# web Macro UI

The `/macro` page's design decisions (MC-3): growth and inflation trends, US against the euro
area. Split out of [`ui-architecture.md`](ui-architecture.md) from the start, as
[`risk-ui.md`](risk-ui.md) and [`labs-ui.md`](labs-ui.md) were for size. It is part of the same
document, so `.claude/rules/architecture.md` applies to it: a change to anything described here
updates this file in the same change. The server side (the route, the data-store client) is in
[`architecture.md`](architecture.md) and [`endpoints.md`](endpoints.md).

## Key decisions

- **Four headline series, hard-coded.** Growth is real GDP (FRED `GDPC1` for the US, Eurostat
  `namq_10_gdp` for the euro area), and inflation is consumer prices (FRED `CPIAUCSL`, Eurostat
  `prc_hicp_minr`), each as the change on the same period a year earlier. `macro_view.py` names
  them. Euro-area HICP is the ECOICOP version 2 dataset: Eurostat froze the older
  `prc_hicp_manr` at December 2025, so reading it would stop the line there (see data-store's
  [`schema.md`](../../data-store/docs/schema.md)). *Rejected: charting every series in data-store's `growth` and `inflation` categories.*
  Since MC-4 those also hold core CPI, core PCE and industrial production, which would crowd two
  headline charts and mix monthly with quarterly data on one axis. A series joins the page on
  purpose, in a later task.
- **One frequency per chart, on a category axis of period starts.** Growth is quarterly and
  inflation monthly, so a chart's two regions share one axis of dates, the union of both. A region
  with no point for a period gets `null` there, so a shorter euro-area history starts later rather
  than being stretched. Labels name the period ("Q3 2026", "Oct 2026"), because data-store dates a
  figure at the start of the period it covers, not when it was published. The intro says so. A
  `time` scale isn't used, for the same reason as the returns chart: it needs a date adapter.
- **Ink only: the region is told by the dash, not by a colour.** US is a solid `--text` line, and
  the euro area a dashed `--text-muted` one, as Labs draws its benchmark. The 2% target is a thin
  dotted `--text-muted` line. *Rejected: gold for one region,* which the issue first asked for.
  Gold is the one accent, kept for controls, and as a line on parchment it is about 2.2:1, under
  the 3:1 a chart's marks need. Forest and oxblood are never used: a growth or inflation rate is
  not a gain or a loss. The note under each chart says which line is which, so the legend is
  in words, not a key.
- **The 2% line is a reference, not a verdict.** Both the Fed and the ECB aim for 2% a year, so
  one line serves both regions. It is drawn on the inflation chart only. Being above or below it
  is described by the numbers, not by colour or copy.
- **The region and range switches work in the browser.** The page fetches each series whole
  (`start=1900-01-01`) and sends it in one data island per chart. `segmented_buttons` for Region
  (Both, US, Euro area) and Range (5Y, 10Y, Max) then redraw every chart at once, as the returns
  chart's switches do. *Rejected: server links with an htmx swap (UX-10).* Each click would refetch
  four series from data-store to show a slice of data the page already holds. The cost is that the
  URL doesn't record the choice, and the switches ship hidden, so without JS there are none. The
  range counts back from each chart's last period: 10Y is ten years of data, not of the calendar.
- **The summary under each chart is the page without JS.** "Latest: US 2.7% (Q3 2026); Euro area
  2.1% (Q3 2026)", numbers and periods in mono, `pct1`'s rounding (one decimal, unsigned unless
  negative: an inflation rate isn't a return). The canvas has a `role="img"` label.
- **Every missing line says why, and failure never reads as "nothing yet".** A region whose call
  failed is "US growth couldn't be loaded.", and one data-store has nothing for (a 404 or no
  points) is "No euro-area growth data yet.". A chart with no line at all says one of the two
  in place of the canvas. When one region failed and the other has no data, the chart says it
  couldn't be loaded and keeps both notes. Without data-store settings, the page shows a warning
  banner ("Macro data isn't set up.") and no charts or switches.
- **No new CSS.** The page reuses `.card`, `.chart-frame`, `.chart-controls`, `.segmented`,
  `.labs-note`, `.chart-note`, `.entry-empty` and the banner macro.
