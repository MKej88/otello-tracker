import assert from "node:assert/strict";
import test from "node:test";
import { chartAxisDigits, chartDatePositions, chartSegments, chartYAxis, CHART_DAY, nearestChartIndex } from "../src/chartScale.ts";

test("graph breaks at explicit missing values and gaps while retaining zero and single observations", () => {
  const days = [0, 1, 2, 4, 20, 21];
  const values = [0, 10, null, 12, 15, 16];
  const samples = days.map((day, i) => ({ x: day * CHART_DAY, value: values[i] }));
  assert.deepEqual(chartSegments(samples, 7 * CHART_DAY), [
    [samples[0], samples[1]], [samples[3]], [samples[4], samples[5]],
  ]);
  assert.deepEqual(chartSegments([{ x: NaN, value: 2 }]), []);
});

test("axis ticks use round steps without clipping and keep zero as the origin on positive bars", () => {
  assert.deepEqual(chartYAxis([12.51, 15.72], 5).ticks, [12, 13, 14, 15, 16]);
  const narrow = chartYAxis([1.9061, 1.9062], 3);
  assert.ok(narrow.min < 1.9061 && narrow.max > 1.9062);
  assert.equal(chartAxisDigits(narrow.step), 5);
  assert.equal(chartAxisDigits(2.5), 1);
  for (const values of [[11.63, 13], [5.2, 5.25], [-2, -1], [13, 13], [0, 0]]) {
    const axis = chartYAxis(values, 4);
    assert.ok(axis.min < Math.min(...values) && axis.max > Math.max(...values));
    assert.ok(axis.ticks.length >= 3 && axis.ticks.length <= 8);
  }
  assert.equal(chartYAxis([100, 5000], 4, true).min, 0);
  assert.equal(chartYAxis([-100, -5000], 4, true).max, 0);
  assert.deepEqual(chartYAxis([0], 4, true).ticks, [0, .0025, .005, .0075, .01]);
  assert.deepEqual(chartYAxis([0], 4, true, 1).ticks, [0, 1]);
});

test("calendar ticks depend on the period and available space", () => {
  const start = Date.parse("2025-12-23"), end = Date.parse("2026-12-23");
  const desktop = chartDatePositions(start, end, 12);
  const mobile = chartDatePositions(start, end, 4);
  assert.equal(desktop[0], start);
  assert.equal(desktop.at(-1), end);
  assert.ok(desktop.length > mobile.length);
  assert.ok(mobile.slice(1, -1).every(tick => new Date(tick).getUTCDate() === 1));
  const short = chartDatePositions(end - CHART_DAY * 7, end, 5);
  assert.ok(short.length >= 4 && short.every(tick => tick % CHART_DAY === 0));
  assert.deepEqual(chartDatePositions(end, end, 5), [end]);
});

test("interaction snaps only to a recorded observation including across gaps", () => {
  assert.equal(nearestChartIndex([], 0), -1);
  assert.equal(nearestChartIndex([1, 3, 50], -1), 0);
  assert.equal(nearestChartIndex([1, 3, 50], 26.5), 1);
  assert.equal(nearestChartIndex([1, 3, 50], 27), 2);
  assert.equal(nearestChartIndex([1, 3, 50], 70), 2);
});
