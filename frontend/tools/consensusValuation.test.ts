import test from "node:test";
import assert from "node:assert/strict";
import { navAtTarget, annualGrowth } from "../src/consensusValuation.ts";

test("Bemobi target changes only its existing NAV contribution", () => {
  assert.deepEqual(navAtTarget(20, 30, 12), { contribution: 18, delta: 6 });
  assert.deepEqual(navAtTarget(20, 10, 12), { contribution: 6, delta: -6 });
  assert.deepEqual(navAtTarget(20, 20, 12), { contribution: 12, delta: 0 });
  assert.equal(navAtTarget(0, 30, 12), null);
  assert.equal(navAtTarget(20, null, 12), null);
  assert.equal(navAtTarget(20, 30, undefined), null);
  assert.equal(navAtTarget(20, 30, Infinity), null);
});

test("growth requires a finite positive comparison base", () => {
  assert.equal(annualGrowth(100, 125), 25);
  assert.equal(annualGrowth(100, 75), -25);
  assert.equal(annualGrowth(0, 125), null);
  assert.equal(annualGrowth(null, 125), null);
  assert.equal(annualGrowth(100, undefined), null);
});
