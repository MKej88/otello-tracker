import test from "node:test";
import assert from "node:assert/strict";
import { allocate, netDividend } from "../src/cashScenarios.ts";

test("buyback precedes dividend, cash reserve stays on balance sheet", () => {
  const result = allocate(100, 10e6, 25, 20, 50, 20, 30)!;
  assert.equal(result.bought, 1e6);
  assert.equal(result.balance, 50);
  assert.equal(result.payout, 30 / 9);
  assert.equal(result.navAfter, 200 / 9);
  assert.equal(allocate(100, 10e6, 25, 20, 51, 20, 30), null);
  assert.equal(allocate(100, 10e6, 25, 0, 0, 20, 30), null);
});

test("net ordinary dividend uses distribution share, payout and withholding once", () => {
  assert.equal(netDividend(100, 40, 10, 2, 75), 54);
  assert.equal(netDividend(-1, 40, 10, 2, 75), null);
});
