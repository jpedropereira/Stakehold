// Unit tests for static/chart_theme.js's pure functions, under Node's built-in runner:
//   node --test services/web/tests/js/
// The script is a classic browser script (the CSP allows no modules or inline code), so it runs
// here unmodified in a bare context and the tests call what it puts on window.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const here = new URL(".", import.meta.url);
const source = readFileSync(new URL("../../src/web/static/chart_theme.js", here), "utf8");
const context = vm.createContext({ window: {} });
vm.runInContext(source, context);
const theme = context.window.StakeholdChartTheme;

// The same cases formatting.py is checked on (tests/unit/test_format_cases.py).
const CASES = JSON.parse(readFileSync(new URL("format_cases.json", here), "utf8"));

test("formatEur matches formatting.money", () => {
  for (const { value, expected } of CASES.money) {
    assert.equal(theme.formatEur(value), expected, `money(${value})`);
  }
});

test("formatEur signed matches formatting.signed_money", () => {
  for (const { value, expected } of CASES.signed_money) {
    assert.equal(theme.formatEur(value, { signed: true }), expected, `signed_money(${value})`);
  }
});

test("formatPct matches formatting.pct", () => {
  for (const { value, expected } of CASES.pct) {
    assert.equal(theme.formatPct(value, 2), expected, `pct(${value})`);
  }
});

test("formatEur with no digits gives whole-euro axis ticks", () => {
  assert.equal(theme.formatEur(2500, { digits: 0 }), "€2,500");
  assert.equal(theme.formatEur(-400, { digits: 0 }), "−€400");
  assert.equal(theme.formatEur(-0.4, { digits: 0 }), "€0");
});

// Where zero sits, as a fraction of the axis's height from the bottom.
const zeroAt = ({ min, max }) => -min / (max - min);

test("zeroAlignedRanges puts every axis's zero at the same height", () => {
  const cases = [
    [[100, 200, 0], [100, 300, 300]],
    [[500, -600, 200], [500, -100, 100]],
    [[-50, -20], [-50, -70]],
    [[300, -900], [-200, 400]],
  ];
  for (const series of cases) {
    const ranges = theme.zeroAlignedRanges(...series);
    const zeros = ranges.map(zeroAt);
    for (const zero of zeros) assert.ok(Math.abs(zero - zeros[0]) < 1e-9, JSON.stringify(series));
  }
});

test("zeroAlignedRanges leaves room above the highest and below the lowest value", () => {
  const [net, total] = theme.zeroAlignedRanges([500, -600, 200], [500, -100, 100]);
  for (const [range, values] of [[net, [500, -600, 200]], [total, [500, -100, 100]]]) {
    assert.ok(range.max > Math.max(...values));
    assert.ok(range.min < Math.min(...values));
  }
});

test("zeroAlignedRanges keeps an axis with only positive values above zero", () => {
  const [net, total] = theme.zeroAlignedRanges([100, 200], [100, 300]);
  assert.equal(net.min, 0);
  assert.equal(total.min, 0);
});

test("zeroAlignedRanges gives an all-zero axis a nominal range, so it still draws", () => {
  const [net, total] = theme.zeroAlignedRanges([0, 0], [0, 0]);
  assert.deepEqual({ ...net }, { min: 0, max: 100 });
  assert.deepEqual({ ...total }, { min: 0, max: 100 });
});

test("zeroAlignedRanges keeps both axes as they are when every value is at or below zero", () => {
  const [net, total] = theme.zeroAlignedRanges([-100, -50], [-300, 0]);
  assert.equal(net.max, 0);
  assert.equal(total.max, 0);
  assert.ok(net.min < -100 && total.min < -300);
});
