import assert from "node:assert/strict";
import test from "node:test";
import { closestHistoryIndex, historyPerformance, historicalScenario, historySegments, historyTime, orderedHistory, rollingDiscountMedian, rollingHistoryBasis, historicalNewsEvents, groupHistoryEvents } from "../src/historyAnalysisModel.ts";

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

test("rolling median uses only prior calendar days and requires warmup and enough daily points",()=>{
  const daily=Array.from({length:400},(_,i)=>({date:new Date(Date.UTC(2025,0,1+i)).toISOString().slice(0,10),discount_pct:i}));
  const r90=rollingDiscountMedian(daily,90), r365=rollingDiscountMedian(daily,365);
  assert.equal(r90[88].median,null);
  assert.equal(r90[89].median,44.5);
  assert.equal(r90[399].median,354.5);
  assert.equal(r365[363].median,null);
  assert.equal(r365[364].median,182);
  assert.equal(r365[399].median,217);
  assert.equal(rollingDiscountMedian([daily[0],daily[399]],365).at(-1)!.median,null);
});
test("rolling basis rejects downsampled and inconsistent longer snapshots",()=>{
  const data={ready:true,observation_count:3,points};
  const selected={ready:true,observation_count:2,points:points.slice(1)};
  assert.deepEqual(rollingHistoryBasis(selected,data),points);
  assert.deepEqual(rollingHistoryBasis({...selected,observation_count:99},data),[]);
  assert.deepEqual(rollingHistoryBasis(selected,{...data,points:[points[0],{...points[1],discount_pct:1},points[2]]}),selected.points);
});
test("only relevant official news with valid dates is marked and sources are safe",()=>{
  const base={id:1,company:"Otello",headline:"Resultat",published_at:"2026-01-02T23:30:00Z",category:"RESULTS",content_type:"OFFICIAL",original_url:"https://example.com/a"};
  const result=historicalNewsEvents([base,{...base,id:2},{...base,id:3,original_url:"javascript:alert(1)",headline:"Utbytte",category:"DIVIDEND"},{...base,id:4,content_type:"OTHER"},{...base,id:5,category:"OTHER"},{...base,id:6,published_at:"invalid"}]);
  assert.equal(result.length,2);
  assert.equal(result[0].date,"2026-01-03");
  assert.equal(result[1].url,null);
  assert.equal(groupHistoryEvents(result,"2026-01-01","2026-01-31")[0].items.length,2);
  assert.deepEqual(groupHistoryEvents(result,"2026-02-01","2026-02-28"),[]);
});
