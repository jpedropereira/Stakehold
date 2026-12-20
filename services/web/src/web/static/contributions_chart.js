// The Contributions page's monthly chart (CT-6): each month's net contribution as a bar, and the
// running total as a line on a second y-axis. The data island is contributions_view.py's
// build_contributions_chart_payload: {months: ["YYYY-MM"], net_eur: [], cumulative_eur: []},
// oldest first, months with no contribution included.
window.StakeholdChartTheme.mount((root) => {
  const canvas = root.querySelector("#contributions-chart");
  const dataEl = document.getElementById("contributions-chart-data");
  if (!canvas || !dataEl || Chart.getChart(canvas)) return;
  const data = JSON.parse(dataEl.textContent);

  // Theme colors, the soft fill and the redraw on a theme change: static/chart_theme.js.
  const theme = window.StakeholdChartTheme;
  let colors = theme.readColors();

  // Agreed for CT-6: ink only. A deposit isn't a gain and a withdrawal isn't a loss, so no
  // forest or oxblood, and gold is kept for controls. The line is solid ink, so it reads first;
  // the bars are a soft ink tint, a withdrawal (below zero) a softer muted one.
  const DEPOSIT_ALPHA = 0.35;
  const WITHDRAWAL_ALPHA = 0.25;

  // Mirrors web/formatting.py's money/signed_money (UI-5), as portfolio_chart.js's formatEur:
  // en grouping, a € prefix, a true minus sign, and no sign on a value that displays as zero.
  // Keep them in step: there's no JS test runner to tie the copies together.
  const formatEur = (value, { signed = false, digits = 2 } = {}) => {
    const magnitude = Math.abs(value).toLocaleString("en-US", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
    const isZero = Number(magnitude.replace(/,/g, "")) === 0;
    const sign = isZero ? "" : value < 0 ? "−" : signed ? "+" : "";
    return `${sign}€${magnitude}`;
  };

  // Every number in mono, the axes' months and euros included.
  const monoFamily = getComputedStyle(document.documentElement)
    .getPropertyValue("--font-mono")
    .trim();
  const tickFont = { family: monoFamily || "monospace" };

  // The two y-axes share their zero, so a bar above the line's zero never sits beside a running
  // total drawn below it: each axis keeps its own scale, and the one with less room below zero
  // is stretched down to match the other. HEADROOM keeps the tallest bar or peak off the edge.
  // The stretched bound is an odd number, so the bounds get no tick label of their own.
  const HEADROOM = 1.08;
  // An axis whose values are all zero (deposits and withdrawals that cancel out) would span
  // €0 to €0, and Chart.js draws nothing on a range of zero, so it gets a nominal €0 to €100.
  const EMPTY_RANGE = 100;
  const bounds = (values) => {
    const lo = Math.min(0, ...values) * HEADROOM;
    const hi = Math.max(0, ...values) * HEADROOM;
    return lo === hi ? { lo: 0, hi: EMPTY_RANGE } : { lo, hi };
  };
  const alignZero = (...axes) => {
    const below = (a) => -a.lo / (a.hi - a.lo);
    const f = Math.max(...axes.map(below));
    // Every value at or below zero on some axis: zero is the top of both, so they agree as is.
    if (f >= 1) return axes.map((a) => ({ min: a.lo, max: a.hi }));
    return axes.map((a) => ({ min: -(f / (1 - f)) * a.hi, max: a.hi }));
  };
  const totalNeverNegative = data.cumulative_eur.every((v) => v >= 0);
  const [netRange, totalRange] = alignZero(bounds(data.net_eur), bounds(data.cumulative_eur));

  // Paints the theme colors onto the datasets and axes, whether of the config before the chart
  // exists or of the live chart on a theme change; a canvas doesn't restyle itself.
  const paint = ([line, bars], { x, net, total }) => {
    line.borderColor = colors.text;
    line.backgroundColor = colors.text;
    const deposit = theme.translucent(colors.text, DEPOSIT_ALPHA);
    const withdrawal = theme.translucent(colors.muted, WITHDRAWAL_ALPHA);
    bars.backgroundColor = data.net_eur.map((value) => (value < 0 ? withdrawal : deposit));
    // Zero is the one line that matters for the bars: above it money went in, below it out.
    net.grid.color = (ctx) => (ctx.tick.value === 0 ? colors.muted : colors.grid);
    for (const axis of [x, net, total]) axis.ticks.color = colors.muted;
  };

  const config = {
    type: "bar",
    data: {
      labels: data.months,
      datasets: [
        {
          type: "line",
          label: "Running total",
          data: data.cumulative_eur,
          yAxisID: "total",
          borderWidth: 2,
          pointRadius: 0,
          order: 0,
        },
        { label: "Net", data: data.net_eur, yAxisID: "net", order: 1 },
      ],
    },
    options: {
      // The .chart-frame around the canvas sets the height (web.css).
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          displayColors: false,
          // Net first, as the key above the chart names it.
          itemSort: (a, b) => b.datasetIndex - a.datasetIndex,
          callbacks: {
            label: (ctx) =>
              ctx.dataset.yAxisID === "net"
                ? `Net ${formatEur(ctx.parsed.y, { signed: true })}`
                : `Running total ${formatEur(ctx.parsed.y)}`,
          },
        },
      },
      scales: {
        // Bars mark their own months, so the x-axis draws no grid.
        x: {
          grid: { display: false },
          ticks: { maxRotation: 0, autoSkipPadding: 16, font: tickFont },
        },
        net: {
          position: "left",
          ...netRange,
          grid: {},
          ticks: {
            includeBounds: false,
            font: tickFont,
            callback: (value) => formatEur(value, { digits: 0 }),
          },
        },
        total: {
          position: "right",
          ...totalRange,
          // One grid is enough: two would cross at unrelated values.
          grid: { drawOnChartArea: false },
          ticks: {
            includeBounds: false,
            font: tickFont,
            // Below zero only to share the bars' zero: a total that never went negative gets
            // no negative labels, which would read as values it reached.
            callback: (value) =>
              value < 0 && totalNeverNegative ? null : formatEur(value, { digits: 0 }),
          },
        },
      },
    },
  };
  // Painted before the chart is built: built bare, Chart.js would give it its default palette
  // and the first draw would animate from that into the theme's ink.
  paint(config.data.datasets, config.options.scales);
  const chart = new Chart(canvas, config);

  // Only the first draw animates.
  theme.onThemeChange(() => {
    colors = theme.readColors();
    paint(chart.data.datasets, chart.options.scales);
    chart.stop();
    chart.update("none");
  }, canvas);
});
