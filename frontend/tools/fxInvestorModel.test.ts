import assert from "node:assert/strict";
import test from "node:test";
import { fxDistribution, fxExposurePerRate, fxScenario } from "../src/fxInvestorModel.ts";

test("FX scenario uses identical baseline and constant holdings", () => {
  const exposure = fxExposurePerRate(20, 10_000_000, 20_000_000);
  assert.equal(exposure, 10);
  assert.deepEqual(fxScenario(2, exposure, 0), {rate:2,delta:0});
  assert.ok(Math.abs(fxScenario(2, exposure, 10)!.delta - 2) < 1e-10);
  assert.ok(Math.abs(fxScenario(2, exposure, -10)!.delta + 2) < 1e-10);
  assert.equal(fxExposurePerRate(20, 10, 0), null);
  assert.equal(fxScenario(2, null, 10), null);
  assert.equal(fxScenario(0, exposure, 10), null);
  assert.equal(fxScenario(2, exposure, -100), null);
});
test("distribution distinguishes price position from percentile", () => {
  const d = fxDistribution([1, 1.1, 1.2, 4], 1.2)!;
  assert.equal(d.percentile, 75);
  assert.ok(Math.abs(d.spotPosition! - 100/15) < 1e-10);
  assert.ok(Math.abs(d.median - 1.15) < 1e-10);
  assert.equal(fxDistribution([1, 2], 3)!.outside, true);
  assert.equal(fxDistribution([1, 2], 3)!.spotPosition, 100);
  assert.equal(fxDistribution([1, 1], 1)!.spotPosition, 50);
  assert.equal(fxDistribution([1, 2], null)!.percentile, null);
  assert.equal(fxDistribution([1, NaN, 0], 1), null);
});
