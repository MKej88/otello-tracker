import test from "node:test";
import assert from "node:assert/strict";
import { historicalSample, impliedMarket, makeScenario, parsePoint, presets, projected, sharedPoint } from "../src/navScenarios.ts";
import { scenarioWorkbook } from "../src/scenarioExport.ts";

const inputs = { currentBemobiPrice: 20, currentBrlNok: 2, holdingShares: 500000,
  otecPrice: 18, sharesOutstanding: 1000000, optionCount: 100000, strikeNok: 15,
  currentPreOptionTotalM: 22, currentBemobiValueM: 20 };

test("laveste, median og høyeste kursmål kombineres med motsatte rabattpersentiler", () => {
  const cards = presets([25, 15, 35, 27], [1, 2], [10, 30], 1.7);
  assert.deepEqual(cards.map(c => c.bemobiPrice), [15, 26, 35]);
  assert.deepEqual(cards.map(c => c.discount), [28, 20, 12]);
  assert.deepEqual(cards.map(c => c.brlNok), [1.1, 1.7, 1.9]);
  assert.equal(presets([], [], [], 1.7)[1].discount, null);
});

test("utelater gamle, fremtidige og manglende observasjoner", () => {
  const rows = ["2020-01-01", "2025-04-01", "2026-01-01", "2025-03-01"].map((date, i) => ({ date, value: i === 3 ? null : i }));
  assert.deepEqual(historicalSample(rows, "2025-05-01"), [rows[1]]);
});

test("begge inverse kurser gir NAV lik OTEC over og under strike", () => {
  for (const otecPrice of [10, 15, 18, 30]) {
    const market = { ...inputs, otecPrice };
    const { price, rate } = impliedMarket(market);
    assert.ok(Math.abs(makeScenario(market, price!, 2).navPerShare - otecPrice) < 1e-10);
    assert.ok(Math.abs(makeScenario(market, 20, rate!).navPerShare - otecPrice) < 1e-10);
  }
  assert.equal(impliedMarket({ ...inputs, otecPrice: 1 }).price, null);
});

test("rabatt påvirker kurs, ikke NAV eller opsjonsoppgjør", () => {
  const scenario = makeScenario(inputs, 18, 2);
  assert.ok(Math.abs(scenario.navPerShare - 21.5 / 1.1) < 1e-10);
  assert.equal(projected(scenario, 15, 18)?.price, scenario.navPerShare * .85);
  assert.equal(makeScenario(inputs, 10, 2).optionSettlementM, 0);
});

test("deling og Excel bruker samme forutsetninger", () => {
  const point = parsePoint("22,5", "1,75", "-5")!;
  assert.deepEqual(sharedPoint("?bmob=22.5&fx=1.75&discount=-5"), point);
  assert.equal(sharedPoint("?bmob=Infinity&fx=2&discount=100"), null);
  assert.equal(parsePoint("2","1","100"), null);
  const sheet = scenarioWorkbook(inputs, point, [20], [2]);
  assert.ok(sheet.includes(String(makeScenario(inputs, 20, 2).navPerShare)));
  assert.ok(sheet.includes('ss:Type="Number">-5<'));
});
