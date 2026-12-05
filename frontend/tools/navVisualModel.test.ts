import assert from "node:assert/strict";
import test from "node:test";
import { buildNavBridge, navValuation, visualDomain } from "../src/navVisualModel.ts";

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
