import assert from "node:assert/strict";
import test from "node:test";
import {focusYAxis,focusDateTicks,nearestFocusIndex,focusChange,focusComparison} from "../src/focusHistoryModel.ts";
const points = [{date:"2026-08-31",value:12},{date:"2026-10-28",value:12.5},{date:"2026-11-20",value:12.75},{date:"2026-11-27",value:13}];
test("axis covers observed rate, currency, negative and flat values",()=>{
  for (const values of [[11.63,13],[5.2,5.25],[-2,-1],[13,13],[0,0]]) {
    const a=focusYAxis(values.map((value,i)=>({date:points[i].date,value})));
    assert.ok(a.min<Math.min(...values)&&a.max>Math.max(...values));
    assert.ok(a.ticks.length>=3&&a.ticks.length<=8);
    assert.ok(a.ticks.every((v,i)=>i===0||v>a.ticks[i-1]));
  }
});
test("date axis uses real calendar dates, including short and long series",()=>{
  const t=focusDateTicks(points[0].date,points.at(-1)!.date,5);
  assert.equal(t.length,5);assert.equal(t[0],"2026-08-31");assert.equal(t.at(-1),"2026-11-27");
  assert.deepEqual(focusDateTicks("2026-11-26","2026-11-27",5),["2026-11-26","2026-11-27"]);
});
test("selection uses closest real observation and revisions do not invent missing values",()=>{
  assert.equal(nearestFocusIndex(points,Date.parse("2026-11-25")),3);
  assert.equal(nearestFocusIndex([],0),-1);
  assert.deepEqual(focusChange(points,7),{delta:0.25,date:"2026-11-20"});
  assert.deepEqual(focusChange(points,30),{delta:0.5,date:"2026-10-28"});
  assert.equal(focusChange(points,180),null);
});

test("comparison exposes the exact prior level and uses the same delta as chart KPIs",()=>{
  assert.deepEqual(focusComparison(points,30),{delta:0.5,date:"2026-10-28",previous:12.5,current:13});
  assert.equal(focusComparison(points,90),null);
  assert.deepEqual(focusComparison([{date:"2026-11-20",value:5.5},{date:"2026-11-27",value:5.5}],7),{delta:0,date:"2026-11-20",previous:5.5,current:5.5});
});
