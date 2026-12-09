import assert from "node:assert/strict";
import test from "node:test";
import { buildNavBridge, navPriceScale, navValuation, visualDomain, waterfallDomain } from "../src/navVisualModel.ts";

test("NAV price and upside use the same snapshot, with percentage points", () => {
  const v = navValuation(25, 20, 24);
  assert.equal(v.price, 20);
  assert.equal(v.upside, 25);
  assert.equal(v.medianPrice, 19);
  assert.equal(v.spread, -4);
  assert.equal(navValuation(20, -25, 0).price, 25);
  assert.ok(Math.abs(navValuation(20, -25, 0).upside! + 20) < 1e-10);
});

test("missing or invalid inputs do not produce misleading values", () => {
  assert.equal(navValuation(25, null, 20).price, null);
  assert.equal(navValuation(25, 100, 20).upside, null);
  assert.equal(navValuation(25, 20, 110).medianPrice, null);
  assert.equal(navValuation(NaN, 20, 20).price, null);
  assert.equal(navValuation(25, 20, undefined).spread, null);
});

test("bridge preserves starts, negative movements, reconciliation and ending NAV", () => {
  const bars = buildNavBridge(20, 22, [
    { key: "bemobi", label: "Bemobi", amount: 3 },
    { key: "cost", label: "Drift", amount: -1.5 },
  ])!;
  assert.deepEqual(bars.map(b => [b.from,b.to]), [[0,20],[20,23],[23,21.5],[21.5,22],[0,22]]);
  assert.equal(bars[3].key, "bridge-reconciliation");
  assert.equal(buildNavBridge(20,22,[{key:"x",label:"X",amount:null}]), null);
  assert.equal(buildNavBridge(undefined,22,[]), null);
  assert.deepEqual(buildNavBridge(20,20,[])!.map(b=>b.key), ["start","end"]);
  assert.deepEqual(visualDomain([-2,10]), {low:-2,high:10});
  assert.deepEqual(visualDomain([0]), {low:0,high:1});
});

test("waterfall uses cumulative values rather than zero totals", () => {
  const bars = buildNavBridge(21.11, 24.09, [
    { key: "bemobi", label: "Bemobi", amount: 2.75 },
    { key: "other", label: "Øvrige", amount: 0.23 },
  ])!;
  const d = waterfallDomain(bars);
  assert.ok(d.low > 0 && d.low < 21.11);
  assert.ok(d.high > 24.09);
  assert.equal(d.baseline, d.low);
  assert.ok(d.ticks.length >= 3 && d.ticks.length <= 9);
});

test("waterfall axis supports unchanged, negative and crossing-zero NAV", () => {
  const flat = waterfallDomain(buildNavBridge(20, 20, [])!);
  assert.ok(flat.low < 20 && flat.high > 20);
  const negative = waterfallDomain(buildNavBridge(-20, -19, [{key:"gain", label:"Gain", amount:1}])!);
  assert.equal(negative.baseline, negative.high);
  assert.ok(negative.high < 0);
  const crossing = waterfallDomain(buildNavBridge(-1, 2, [{key:"gain",label:"Gain",amount:3}])!);
  assert.equal(crossing.baseline, 0);
  assert.ok(crossing.low < -1 && crossing.high > 2);
});


test("NAV price scale has meaningful positive ticks and includes all references", () => {
  const d = navPriceScale([18.47, 18.60, 20, 23.89])!;
  assert.ok(d.low > 0 && d.low <= 18.47);
  assert.ok(d.high >= 23.89);
  assert.deepEqual(d.ticks, [18, 20, 22, 24, 26]);
  assert.ok(d.ticks.every(t => t > 0 && t >= d.low && t <= d.high));
});

test("NAV price scale handles equal prices, missing inputs and a large spread", () => {
  const flat = navPriceScale([20, 20])!;
  assert.ok(flat.low < 20 && flat.high > 20);
  assert.equal(navPriceScale([NaN, 20, 0]), null);
  const wide = navPriceScale([1, 100])!;
  assert.ok(wide.low > 0 && wide.low <= 1 && wide.high >= 100);
  assert.ok(wide.ticks.length <= 8);
});
