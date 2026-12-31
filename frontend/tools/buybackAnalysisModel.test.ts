import assert from "node:assert/strict";
import test from "node:test";
import { cashCapacityShares, simulateBuyback, priceGate, verifiedProgress, completionTempos } from "../src/buybackAnalysisModel.ts";

test("cash capacity only includes whole shares affordable above the buffer", () => {
  assert.equal(cashCapacityShares(80, 75, 18), 277_777);
  assert.equal(cashCapacityShares(80, 75, 20), 250_000);
  assert.equal(cashCapacityShares(75.000015, 75, 18), 0);
  assert.equal(cashCapacityShares(75.000018, 75, 18), 1);
  assert.equal(cashCapacityShares(75, 75, 18), 0);
});

test("NAV scenario uses current outstanding shares and actual cash, refuses invalid mandate",()=>{
  const s=simulateBuyback(25,1000,100,20,20)!;
  assert.equal(s.cash,2000);
  assert.ok(Math.abs(s.after-23000/900)<1e-10);
  assert.ok(s.effect>0);
  assert.equal(simulateBuyback(25,1000,100,21,20),null);
  assert.equal(simulateBuyback(25,100,100,20,20),null);
  assert.equal(simulateBuyback(null,1000,100,20,20),null);
  assert.equal(simulateBuyback(25,1000,0,20,20)?.effect,0);
  assert.equal(priceGate(21,20).state,"blocked");
  assert.equal(priceGate(20,20).state,"at");
  assert.equal(priceGate(null,20).state,"unknown");
});
test("cumulative chart reconciles exact program total, not sum of overlapping weekly purchases",()=>{
  const p=[{date:"2026-01-09",shares:100},{date:"2026-01-16",shares:200}];
  assert.deepEqual(verifiedProgress(p,"2026-01-01","2026-01-16",200,500),p);
  assert.deepEqual(verifiedProgress(p,"2026-01-01","2026-01-16",250,500),[]);
  assert.deepEqual(verifiedProgress([...p,{date:"2026-01-23",shares:150}],"2026-01-01","2026-01-23",150,500),[]);
});
test("conditional completion scenarios are capped, distinguish deadline and reject blocked/stale inputs",()=>{
  const args={asOf:"2026-01-16",latest:"2026-01-09",firstEnd:"2026-01-23",remaining:300,maximum:500,deadline:"2026-02-01",low:50,base:100,high:200,allowed:true};
  const s=completionTempos(args);
  assert.deepEqual(s.map(t=>t.date),["2026-02-27","2026-02-06","2026-01-30"]);
  assert.equal(s[0].beyond,true);
  assert.equal(s[2].points.at(-1)?.shares,500);
  assert.ok(completionTempos({...args,allowed:false}).every(t=>!t.date));
  assert.ok(completionTempos({...args,asOf:"2026-01-24"}).every(t=>!t.date));
});

test("Friday forecast remains valid through its last day without overlapping reported purchases",()=>{
  const args={asOf:"2026-12-11",latest:"2026-12-04",firstEnd:"2026-12-11",remaining:160000,maximum:2190000,low:80000,base:160000,high:200000,allowed:true};
  const scenarios=completionTempos(args);
  assert.deepEqual(scenarios.map(t=>t.date),["2026-12-18","2026-12-11","2026-12-11"]);
  assert.equal(scenarios[1].points[0].shares,2030000);
  assert.equal(scenarios[1].points.at(-1)?.shares,2190000);
  assert.ok(completionTempos({...args,latest:"2026-12-11"}).every(t=>!t.date&&t.reason==="Venter på neste ukeprognose"));
  assert.ok(completionTempos({...args,asOf:"2026-12-12"}).every(t=>!t.date&&t.reason==="Venter på neste ukeprognose"));
  assert.ok(completionTempos({...args,asOf:"2026-12-12",latest:"2026-12-11",firstEnd:"2026-12-18"}).every(t=>t.date));
  assert.ok(completionTempos({...args,allowed:false}).every(t=>!t.date));
  assert.equal(completionTempos({...args,low:0})[0].reason,"Ingen kjøp ved dette tempoet");
});
