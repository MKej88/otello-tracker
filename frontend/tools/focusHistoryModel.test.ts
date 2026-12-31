import assert from "node:assert/strict";
import test from "node:test";
import {focusChange,focusComparison} from "../src/focusHistoryModel.ts";
const points = [{date:"2026-08-31",value:12},{date:"2026-10-28",value:12.5},{date:"2026-11-20",value:12.75},{date:"2026-11-27",value:13}];
test("revisions do not invent missing observations",()=>{
  assert.deepEqual(focusChange(points,7),{delta:0.25,date:"2026-11-20"});
  assert.deepEqual(focusChange(points,30),{delta:0.5,date:"2026-10-28"});
  assert.equal(focusChange(points,180),null);
});

test("comparison exposes the exact prior level and uses the same delta as chart KPIs",()=>{
  assert.deepEqual(focusComparison(points,30),{delta:0.5,date:"2026-10-28",previous:12.5,current:13});
  assert.equal(focusComparison(points,90),null);
  assert.deepEqual(focusComparison([{date:"2026-11-20",value:5.5},{date:"2026-11-27",value:5.5}],7),{delta:0,date:"2026-11-20",previous:5.5,current:5.5});
});
