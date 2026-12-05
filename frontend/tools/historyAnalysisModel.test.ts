import assert from "node:assert/strict";
import test from "node:test";
import { closestHistoryIndex, historyPerformance, historicalScenario, historySegments, historyTime, orderedHistory } from "../src/historyAnalysisModel.ts";

const points = [
  {date:"2026-01-02",nav_per_share:20,otec_price:15,discount_pct:25},
  {date:"2026-01-05",nav_per_share:21,otec_price:16,discount_pct:23.8},
  {date:"2026-01-20",nav_per_share:25,otec_price:20,discount_pct:20},
];
test("time-based pointer selects closest actual observation",()=>{
  assert.equal(closestHistoryIndex(points,historyTime("2026-01-12")),1);
  assert.equal(closestHistoryIndex(points,historyTime("2026-01-14")),2);
  assert.ok(Number.isNaN(historyTime("2026-02-30")));
  assert.deepEqual(orderedHistory([points[2],points[0],points[1],points[1]]),points);
});
test("daily series breaks at gaps over one calendar week, not weekends",()=>{
  assert.deepEqual(historySegments(points,"nav_per_share",true).map(s=>s.length),[2,1]);
  assert.deepEqual(historySegments(points,"nav_per_share",false).map(s=>s.length),[3]);
  assert.deepEqual(historySegments([points[0],{...points[1],nav_per_share:null},points[2]],"nav_per_share",false).map(s=>s.length),[1,1]);
});
test("period performance uses common actual endpoints, not live or total returns",()=>{
  const p=historyPerformance(points)!;
  assert.equal(p.nav,25);
  assert.ok(Math.abs(p.price!-100/3)<1e-8);
  assert.equal(p.discount,-5);
  assert.equal(historyPerformance([points[0]]),null);
  assert.equal(historyPerformance([{...points[0],otec_price:0},points[2]])!.price,null);
});
test("scenario prices use percentage points and support premiums and absent inputs",()=>{
  assert.deepEqual(historicalScenario(25,20,20),{theoretical:20,change:0});
  assert.deepEqual(historicalScenario(25,-20,20),{theoretical:30,change:50});
  assert.deepEqual(historicalScenario(25,110,20),{theoretical:null,change:null});
  assert.deepEqual(historicalScenario(25,20,undefined),{theoretical:20,change:null});
});
