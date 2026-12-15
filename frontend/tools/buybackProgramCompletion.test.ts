import assert from "node:assert/strict";
import test from "node:test";
import { isCompletedBuybackProgram } from "../src/buybackProgramCompletion.ts";

test("completed buyback is distinguished from a subsequent live mandate", () => {
  const completed = {status: "COMPLETED", max_shares: 2192046, cumulative_shares: 2192046, remaining_shares: 0};
  assert.equal(isCompletedBuybackProgram(completed), true);
  assert.equal(isCompletedBuybackProgram({status: "ACTIVE", max_shares: 100000, cumulative_shares: 0, remaining_shares: 100000}), false);
  assert.equal(isCompletedBuybackProgram({...completed, cumulative_shares: 2192045}), false);
  assert.equal(isCompletedBuybackProgram({...completed, status: "ACTIVE"}), false);
  assert.equal(isCompletedBuybackProgram({...completed, max_shares: 0, cumulative_shares: 0}), false);
  assert.equal(isCompletedBuybackProgram(undefined), false);
});
