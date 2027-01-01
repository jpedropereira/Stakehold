// What every chart script shares: the theme's colors, read at runtime, a redraw when the
// theme changes, and a draw after a section swap. Loaded (deferred) before the chart scripts that use it, so they find
// `StakeholdChartTheme` once DOMContentLoaded fires.
window.StakeholdChartTheme = {
  // Semantic tokens, not brand tokens, so a chart follows the theme like the rest of the page.
  // Custom properties resolve their var() references, so these are real colors.
  readColors() {
    const style = getComputedStyle(document.documentElement);
    const read = (name) => style.getPropertyValue(name).trim();
    return {
      gain: read("--gain"),
      loss: read("--loss"),
      text: read("--text"),
      muted: read("--text-muted"),
      grid: read("--border"),
    };
  },

  // Mirrors web/formatting.py's money/signed_money (UI-5): en grouping, a € prefix, a true minus
  // sign, and no sign on a value that displays as zero; `digits: 0` for an axis's whole euros.
  // Tied to formatting.py by the cases both are tested on (tests/js/format_cases.json). They
  // agree on every value a chart gets, which come from Decimals at whole cents. They can differ
  // on a float that sits just below a tie in binary (1.005), which formatting.py rounds up.
  formatEur(value, { signed = false, digits = 2 } = {}) {
    const magnitude = Math.abs(value).toLocaleString("en-US", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
    const isZero = Number(magnitude.replace(/,/g, "")) === 0;
    const sign = isZero ? "" : value < 0 ? "−" : signed ? "+" : "";
    return `${sign}€${magnitude}`;
  },

  // Mirrors web/formatting.py's pct: a signed percentage, a true minus sign, and no sign on a
  // value that displays as zero, tied to it as formatEur is. Here so the Labs growth and
  // drawdown charts share one copy.
  formatPct(fraction, digits) {
    const magnitude = Math.abs(fraction * 100).toFixed(digits);
    const isZero = Number(magnitude) === 0;
    const sign = isZero ? "" : fraction < 0 ? "−" : "+";
    return `${sign}${magnitude}%`;
  },

  // A {min, max} for each series' y-axis, with every axis's zero at the same height, so a chart
  // with two axes (CT-6's bars and running total) never draws a value above one zero beside one
  // below the other. Each axis keeps its own scale, and the one with less room below zero is
  // stretched down to match the other. HEADROOM keeps the tallest value off the edge. The
  // stretched bound is an odd number, so it gets no tick label of its own (ticks.includeBounds
  // false). An all-zero series would span 0 to 0, which Chart.js draws nothing on, so it gets a
  // nominal 0 to EMPTY_RANGE. The series must agree in sign: one that never goes above zero
  // beside one that does has no shared zero, and gets its own range as is.
  zeroAlignedRanges(...series) {
    const HEADROOM = 1.08;
    const EMPTY_RANGE = 100;
    const axes = series.map((values) => {
      const lo = Math.min(0, ...values) * HEADROOM;
      const hi = Math.max(0, ...values) * HEADROOM;
      return lo === hi ? { lo: 0, hi: EMPTY_RANGE } : { lo, hi };
    });
    const below = (a) => -a.lo / (a.hi - a.lo);
    const f = Math.max(...axes.map(below));
    // An axis with every value at or below zero: zero is its top, as it is of the others.
    if (f >= 1) return axes.map((a) => ({ min: a.lo, max: a.hi }));
    return axes.map((a) => ({ min: -(f / (1 - f)) * a.hi, max: a.hi }));
  },

  // `color` at `alpha`, for a soft fill (the drawdown's area, a rolling Sharpe's ± 1 s.e.
  // band). A token can be written as hex or rgb(), so a canvas normalizes it first: its
  // fillStyle reads back as #rrggbb for any opaque color.
  translucent(color, alpha) {
    const probe = document.createElement("canvas").getContext("2d");
    probe.fillStyle = color;
    const hex = probe.fillStyle;
    if (!/^#[0-9a-f]{6}$/i.test(hex)) return color;
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  },

  // `text` cut to fit `maxWidth` in the font set on `ctx`, ending in "…" when cut. "" when
  // fewer than MIN characters would be left: a stub says nothing. For a tooltip line, which
  // Chart.js doesn't wrap, so a long instrument name would run past the canvas edge and be
  // clipped (UX-3).
  fitText(ctx, text, maxWidth) {
    const MIN = 4;
    if (ctx.measureText(text).width <= maxWidth) return text;
    for (let length = text.length - 1; length >= MIN; length--) {
      const cut = `${text.slice(0, length).trimEnd()}…`;
      if (ctx.measureText(cut).width <= maxWidth) return cut;
    }
    return "";
  },

  // A canvas doesn't restyle itself, so `redraw` runs when the OS switches scheme (only
  // visible with no manual choice, but harmless otherwise) or on the header toggle
  // (static/theme.js). Given its `canvas`, the listener drops itself once a section swap
  // (UX-10) has taken the canvas off the page, so redraws don't pile up with each swap.
  onThemeChange(redraw, canvas) {
    const scheme = window.matchMedia("(prefers-color-scheme: dark)");
    const listener = () => {
      if (canvas && !canvas.isConnected) {
        scheme.removeEventListener("change", listener);
        document.removeEventListener("stakehold:themechange", listener);
        return;
      }
      redraw();
    };
    scheme.addEventListener("change", listener);
    document.addEventListener("stakehold:themechange", listener);
  },

  // Runs `draw(root)` once the page has loaded, with the document as root, and again for each
  // section a switch swaps in (UX-10, static/section_swap.js), with that section as root, so a
  // chart script draws the canvases under root. A swap replaces the section's markup, so its
  // canvases are new, with no chart on them; the charts on the old ones, now off the page, are
  // destroyed first. Not those under root: each chart script mounts, so another script's new
  // chart may already be there.
  mount(draw) {
    const run = (root) => {
      for (const chart of Object.values(Chart.instances)) {
        if (!chart.canvas.isConnected) chart.destroy();
      }
      draw(root);
    };
    document.addEventListener("DOMContentLoaded", () => run(document));
    document.body.addEventListener("htmx:afterSettle", (event) => {
      const root = event.target;
      if (root instanceof Element && root.hasAttribute("data-swap-region")) run(root);
    });
  },
};

// Charts don't animate for anyone who asked their system for less motion (RT-4), following the
// setting if it changes. Every chart script loads after this one, and none sets its own
// animation, so the default covers them all. Guarded so the file also loads under Node's tests.
if (typeof Chart !== "undefined" && window.matchMedia) {
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
  const motion = Chart.defaults.animation;
  const follow = () => {
    Chart.defaults.animation = reduce.matches ? false : motion;
  };
  follow();
  reduce.addEventListener("change", follow);
}
