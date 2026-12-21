// /macro's growth and inflation charts (MC-3). A canvas[data-macro] names its data island,
// macro_view's payload: {dates, periods, series: [{region, label, values}], target}. `dates` are
// period starts (ISO), `periods` their labels ("Q3 2026", "Oct 2026"), and each series' values
// are percentages (3.1 is 3.1%), null where the region has no point for that period.
//
// The region and range switches drive every chart on the page at once, in the browser, over the
// whole series the page was sent (docs/macro-ui.md).
window.StakeholdChartTheme.mount((root) => {
  const canvases = root.querySelectorAll("canvas[data-macro]");
  if (!canvases.length) return;

  // Theme colors and the redraw on a theme change: static/chart_theme.js.
  const theme = window.StakeholdChartTheme;
  let colors = theme.readColors();

  // Agreed for MC-3: ink only. A growth or inflation rate is not a gain or a loss, so no forest
  // or oxblood, and gold is the controls' accent (and under 3:1 as a line on parchment). The
  // region is told by the dash, not a color: US solid ink, the euro area dashed muted ink, the
  // 2% target a thin dotted muted line.
  const STYLES = {
    US: { width: 2, dash: [], color: () => colors.text },
    EA: { width: 2, dash: [6, 4], color: () => colors.muted },
  };
  const TARGET_DASH = [2, 3];

  const state = { region: "both", range: "10y" };
  const YEARS = { "5y": 5, "10y": 10 };

  // Mirrors web/formatting.py's pct1 for a value already in percent: one decimal, unsigned
  // unless negative, with a true minus sign. Keep the two in step.
  const formatPct = (value) => {
    const fixed = Math.abs(value).toFixed(1);
    const sign = value < 0 && Number(fixed) !== 0 ? "−" : "";
    return `${sign}${fixed}%`;
  };
  // An axis tick: whole numbers without the ".0".
  const formatTick = (value) => {
    const fixed = Math.abs(value).toFixed(Number.isInteger(value) ? 0 : 1);
    const sign = value < 0 && Number(fixed) !== 0 ? "−" : "";
    return `${sign}${fixed}%`;
  };

  // The index of the first period inside the chosen range, counted back from the chart's last
  // period, so 10Y is the last ten years of data, not of the calendar.
  const firstIndex = (dates) => {
    const years = YEARS[state.range];
    if (!years || !dates.length) return 0;
    const last = dates[dates.length - 1];
    const cutoff = `${Number(last.slice(0, 4)) - years}${last.slice(4)}`;
    const index = dates.findIndex((day) => day > cutoff);
    return index === -1 ? 0 : index;
  };

  // As risk_rolling_chart.js: Chart.js sizes its date ticks against a width that leaves out the
  // y axis, so the count is capped by the plot's real width.
  const LABEL_GAP = 12;
  const labelLimit = (chart, canvasWidth, sample) => {
    if (!chart.chartArea) return undefined;
    const { ctx } = chart;
    ctx.save();
    ctx.font = Chart.helpers.toFont(chart.scales.x.options.ticks.font).string;
    const labelWidth = ctx.measureText(sample ?? "").width;
    ctx.restore();
    const plot = canvasWidth - chart.chartArea.left;
    return Math.max(2, Math.floor(plot / (labelWidth + LABEL_GAP)));
  };

  const draw = (canvas, data) => {
    // Each line's region by dataset index, kept off the dataset itself: a string property of
    // our own on a dataset left a toggled chart frozen mid-animation (labs_chart.js).
    const regions = data.series.map((series) => series.region);
    const hasTarget = data.target !== null;
    const datasets = data.series.map((series) => ({
      label: series.label,
      data: [],
      borderWidth: STYLES[series.region].width,
      borderDash: STYLES[series.region].dash,
      spanGaps: true,
    }));
    if (hasTarget) {
      datasets.push({
        label: `${formatTick(data.target)} target`,
        data: [],
        borderWidth: 1,
        borderDash: TARGET_DASH,
      });
    }

    const chart = new Chart(canvas, {
      type: "line",
      data: { labels: [], datasets },
      options: {
        // The .chart-frame around the canvas sets the height (web.css).
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        elements: { point: { radius: 0 } },
        plugins: {
          legend: { display: false },
          tooltip: {
            displayColors: false,
            filter: (item) => item.raw !== null,
            callbacks: {
              label: (ctx) => `${ctx.dataset.label}: ${formatPct(ctx.parsed.y)}`,
            },
          },
        },
        onResize: (chart, size) => {
          chart.options.scales.x.ticks.maxTicksLimit = labelLimit(
            chart,
            size.width,
            data.periods[0],
          );
        },
        scales: {
          x: { grid: {}, ticks: { maxRotation: 0, autoSkipPadding: 24 } },
          y: { grid: {}, ticks: { callback: (value) => formatTick(value) } },
        },
      },
    });

    let firstRender = true;
    const render = () => {
      const start = firstIndex(data.dates);
      chart.data.labels = data.periods.slice(start);
      data.series.forEach((series, i) => {
        const dataset = chart.data.datasets[i];
        dataset.data = series.values.slice(start);
        dataset.hidden = state.region !== "both" && state.region !== regions[i];
        dataset.borderColor = STYLES[regions[i]].color();
        dataset.backgroundColor = dataset.borderColor;
      });
      if (hasTarget) {
        const target = chart.data.datasets[data.series.length];
        target.data = chart.data.labels.map(() => data.target);
        target.borderColor = colors.muted;
        target.backgroundColor = colors.muted;
      }
      chart.options.scales.x.ticks.maxTicksLimit = labelLimit(chart, chart.width, data.periods[0]);
      chart.options.scales.x.grid.color = colors.grid;
      // Zero is the one reference both charts share: no growth, no change in prices.
      chart.options.scales.y.grid.color = (ctx) =>
        ctx.tick.value === 0 ? colors.muted : colors.grid;
      for (const axis of [chart.options.scales.x, chart.options.scales.y]) {
        axis.ticks.color = colors.muted;
      }
      // As portfolio_chart.js: stop a first draw's animation still running, or a quick click
      // leaves the old range drawn against the new axis.
      if (!firstRender) chart.stop();
      chart.update(firstRender ? undefined : "none");
      firstRender = false;
    };
    render();
    return render;
  };

  const renders = [];
  for (const canvas of canvases) {
    const dataEl = document.getElementById(canvas.dataset.macro);
    if (!dataEl || Chart.getChart(canvas)) continue;
    renders.push(draw(canvas, JSON.parse(dataEl.textContent)));
  }

  // The switches ship hidden (they'd do nothing without this script).
  const controls = document.querySelector(".chart-controls");
  if (controls) {
    controls.hidden = false;
    controls.addEventListener("click", (event) => {
      const button = event.target.closest("button");
      if (!button) return;
      const group = button.closest("[role=group]");
      if (button.dataset.macroRegion) state.region = button.dataset.macroRegion;
      else if (button.dataset.macroRange) state.range = button.dataset.macroRange;
      else return;
      for (const other of group.querySelectorAll("button")) {
        other.setAttribute("aria-pressed", String(other === button));
      }
      for (const render of renders) render();
    });
  }

  theme.onThemeChange(() => {
    colors = theme.readColors();
    for (const render of renders) render();
  }, canvases[0]);
});
