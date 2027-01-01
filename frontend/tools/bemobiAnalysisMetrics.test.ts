import assert from "node:assert/strict";
import test from "node:test";
import { estimateYears, historyWindow, positiveRatio, scenarioValue } from "../src/bemobiAnalysisMetrics.ts";
import { osloCalendarYear } from "../src/uiFormat.ts";

test("historikk beholder kvartalshull og sorterer, uten oppdiktede verdier", () => {
  const facts = [{ period: "3Q26", amount: 10 }, { period: "4Q24", amount: 4 }, { period: "1Q26", amount: 8 }];
  const result = historyWindow(facts, 8);
  assert.equal(result.length, 8);
  assert.equal(result[0].period, "4Q24");
  assert.equal(result[6].period, "2Q26");
  assert.equal(result[6].fact, null);
  assert.equal(result[7].fact?.amount, 10);
  assert.deepEqual(historyWindow([], 8), []);
});
test("manglende eller ugyldige estimater gir ikke TTM-reserve", () => {
  assert.equal(positiveRatio(20, null), null);
  assert.equal(positiveRatio(20, 0), null);
  assert.equal(positiveRatio(20, NaN), null);
  assert.equal(positiveRatio(20, 10), 2);
  assert.equal(scenarioValue(null, 14, 20), null);
  assert.equal(scenarioValue(2, 14, null), null);
  const result = scenarioValue(2, 14, 20);
  assert.equal(result?.price, 28);
  assert.ok(Math.abs(result!.changePct - 40) < 1e-10);
});
test("fremoverskuende estimater rullerer ved nyttår i Oslo", () => {
  const estimates = [{ year: 2027 }, { year: 2025 }, { year: 2026 }, { year: 2028 }];
  const before = osloCalendarYear(new Date("2026-12-31T22:59:59Z"));
  const after = osloCalendarYear(new Date("2026-12-31T23:00:00Z"));
  assert.deepEqual(estimateYears(estimates, before), [{ year: 2026 }, { year: 2027 }, { year: 2028 }]);
  assert.deepEqual(estimateYears(estimates, after), [{ year: 2027 }, { year: 2028 }]);
  assert.deepEqual(estimateYears([{ year: 2026 }], after), []);
});
