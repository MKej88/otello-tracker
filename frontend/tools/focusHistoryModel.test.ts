import assert from "node:assert/strict";
import test from "node:test";
import {focusChange,focusComparison,focusRatePathForYear} from "../src/focusHistoryModel.ts";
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

test("a December Focus snapshot keeps estimates attached to their original forecast years", () => {
  const december = {
    current: 15,
    current_year_estimate: 14.5,
    next_year_estimate: 12,
    expected_change_to_current_year_bp: -50,
    expected_change_to_next_year_bp: -300,
  };
  const selic = { "2026": { median: 14.5 }, "2027": { median: 12 } };
  assert.deepEqual(focusRatePathForYear(2026, 2026, selic, december), december);
  assert.deepEqual(focusRatePathForYear(2027, 2026, selic, december), {
    current: 15,
    current_year_estimate: 12,
    next_year_estimate: null,
    expected_change_to_current_year_bp: -300,
    expected_change_to_next_year_bp: null,
  });
});
