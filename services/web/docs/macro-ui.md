# web Macro UI

The `/macro` page's design decisions: a strip of snapshot tiles (MC-7), then growth and
inflation charts (MC-3), US against the euro area. Split out of [`ui-architecture.md`](ui-architecture.md) from the start, as
[`risk-ui.md`](risk-ui.md) and [`labs-ui.md`](labs-ui.md) were for size. It is part of the same
document, so `.claude/rules/architecture.md` applies to it: a change to anything described here
updates this file in the same change. The server side (the route, the data-store client) is in
[`architecture.md`](architecture.md) and [`endpoints.md`](endpoints.md).

## Key decisions

- **The snapshot: eight tiles, four per region (MC-7).** Headline inflation, core inflation, GDP
  growth and unemployment, in the same order for the US and the euro area, so the two rows
  compare by column. Each has the latest value, a direction word, the change over 3 and over 12
  months in points, and the period and release. The charts show the history; the tiles say where
  it stands now. They reuse `.summary-tiles` and `.tile`.
- **The direction is one rule: the 3-month change, and "steady" under 0.2 points.**
  `macro_trend.py` compares the change rounded to one decimal, as the tile prints it, so the word
  never contradicts the figure: +0.15 shows as +0.2 and reads "rising". The page states the rule.
  - *Why 0.2.* Since 2000 the median 3-month move is about 0.1 to 0.2 points for core inflation
    and unemployment, and 0.3 to 0.5 for headline inflation and GDP growth (dev database, January
    2027). At 0.2 the quiet series read steady about half the time and the others about a fifth.
  - *Rejected: a threshold per series.* It would fit each one better, but equal changes would get
    different words and one sentence couldn't explain it.
  - **Known limitation:** a slow drift reads "steady". Euro-area unemployment rose 0.3 points in
    the year to October 2026, 0.1 over the last three months. The 12-month change is on the tile
    for that reason.
- **Changes are matched by date, never by counting points.** The series have gaps: US CPI has no
  October 2025 figure, so no annual rate for October 2026 either. Counting back three points
  across a gap would compare the wrong months. When the earlier period is missing, the change is
  "—", and without a 3-month change the tile says "No 3-month comparison" in place of a
  direction.
- **"Release" is the publication's name, not its date.** A tile reads "Nov 2026 · CPI, BLS". The
  period shows how far behind the figure is. data-store stores no publication dates, and showing
  them would need a new ingest and a schema change.
- **US core inflation is core CPI, not core PCE.** The Fed's target is set on PCE, but core CPI
  pairs with the headline CPI tile beside it and is the closer match to core HICP.
- **A direction is words only: no arrow and no colour.** Rising unemployment and rising growth
  mean different things, and neither is a gain or a loss.
- **The switches sit below the tiles,** because Region and Range change only the charts. The tiles
  always show both regions.
- **Four charted series, hard-coded.** Growth is real GDP (FRED `GDPC1` for the US, Eurostat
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
  the series from data-store to show a slice of data the page already holds. The cost is that the
  URL doesn't record the choice, and the switches ship hidden, so without JS there are none. The
  range counts back from each chart's last period: 10Y is ten years of data, not of the calendar.
- **The summary under each chart is the page without JS.** "Latest: US 2.7% (Q3 2026); Euro area
  2.1% (Q3 2026)", numbers and periods in mono, `pct1`'s rounding (one decimal, unsigned unless
  negative: an inflation rate isn't a return). The canvas has a `role="img"` label.
- **Every missing line says why, and failure never reads as "nothing yet".** A region whose call
  failed is "US growth couldn't be loaded.", and one data-store has nothing for (a 404 or no
  points) is "No euro-area growth data yet.". A chart with no line at all says one of the two
  in place of the canvas. When one region failed and the other has no data, the chart says it
  couldn't be loaded and keeps both notes. A tile says "No data yet." or "Couldn't be loaded."
  by the same rule, and the other tiles still show. Without data-store settings, the page shows a warning
  banner ("Macro data isn't set up.") and no tiles, charts or switches.
- **Little new CSS.** The page reuses `.card`, `.chart-frame`, `.chart-controls`, `.segmented`,
  `.labs-note`, `.chart-note`, `.entry-empty`, the summary tiles and the banner macro. MC-7 adds
  the tile's caption lines (`.tile-trend`, `.tile-note`, `.tile-source`) and the strip's headings
  (`.macro-snapshot`), which sit on the page rather than in a card.
