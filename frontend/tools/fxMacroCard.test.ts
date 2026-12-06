import assert from "node:assert/strict";
import test from "node:test";
import {readFileSync} from "node:fs";
const source=readFileSync(new URL("../src/FxMacroCard.tsx",import.meta.url),"utf8");
test("macro reuses Brazil snapshot and does not invent Norwegian rates",()=>{
  assert.match(source,/\/api\/brazil\/dashboard/);
  assert.match(source,/points_by_year/);
  assert.match(source,/snapshot_stale/);
  assert.match(source,/rate_spread_pp/);
  assert.match(source,/DCOILBRENTEU/);
  assert.match(source,/sourceStatus/);
  assert.match(source,/refreshFailed\|\|spread==null/);
  assert.match(source,/data.*calendar/);
});
