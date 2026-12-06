import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const page = readFileSync(new URL("../src/FxPage.tsx", import.meta.url), "utf8");
const css = readFileSync(new URL("../src/fx-page.css", import.meta.url), "utf8");

test("BRL/NOK chart sizes its viewBox to the available width", () => {
  assert.match(page, /useLayoutEffect\(/);
  assert.match(page, /ResizeObserver\(measure\)/);
  assert.match(page, /const width = chartWidth;/);
  assert.match(page, /const height = width < 620 \? 270 : 330;/);
  assert.match(page, /viewBox={`0 0 \$\{width\} \$\{height\}`}/);
  assert.match(css, /\.fxChart\s*\{\s*height: auto;\s*min-height: 0;/);
});

test("sensitivity cells keep the five original financial columns as mobile labels", () => {
  for (const label of ["BRL-bevegelse", "BRL/NOK", "Bemobi-post", "Endring", "Direkte / OTEC"]) {
    assert.ok(page.includes(`data-label="${label}"`), `Missing mobile label: ${label}`);
  }
  assert.match(css, /\.fxTable tbody td::before\s*\{\s*content: attr\(data-label\);/);
  assert.match(css, /\.fxTable tbody tr\.current\s*\{/);
});

test("mobile FX layout keeps filters, KPIs, history, and scenarios readable", () => {
  assert.match(css, /@media \(max-width: 680px\)/);
  assert.match(css, /\.fxRangeButtons\s*\{\s*display: grid;/);
  assert.match(css, /\.fxKpi:first-child,\s*\.fxKpi:last-child\s*\{\s*grid-column: auto;/);
  assert.match(css, /\.fxHistorySummary > div:last-child\s*\{\s*grid-column: 1 \/ -1;/);
  assert.match(css, /\.fxTableWrap\s*\{\s*min-width: 0;\s*overflow: visible;/);
});


test("tablet FX layout confines the wide sensitivity table to its scroll container", () => {
  assert.match(css, /\.fxPage\s*\{[^}]*grid-template-columns: minmax\(0, 1fr\);[^}]*min-width: 0;/s);
  assert.match(css, /\.fxPage > \*,\s*\.fxTwoColumn > \*,\s*\.fxChartWrap\s*\{\s*min-width: 0;/);
  assert.match(css, /\.fxTableWrap\s*\{[^}]*max-width: 100%;[^}]*overflow-x: auto;[^}]*overscroll-behavior-x: contain;/s);
  assert.match(css, /@media \(max-width: 900px\)\s*\{\s*\.fxTwoColumn,\s*\.fxContextGrid\s*\{\s*grid-template-columns: minmax\(0, 1fr\);/);
  assert.match(css, /\.fxTable\s*\{[^}]*min-width: 720px;/s);
});


test("operational FX uses documented Q3 organic growth and preserves Q2 comparison", () => {
  assert.match(page, /<h2>3Q26: 15 % → 17 %<\/h2>/);
  assert.match(page, /Organisk omsetningsvekst \(ekskl\. Paytime\)/);
  assert.match(page, /2 prosentpoeng, ned fra 5 prosentpoeng i 2Q26/);
  assert.match(page, /Bemobis resultatrapport 3Q26, 12\.11\.2026, side 1/);
  assert.match(page, /d6585680-2620-41e0-af83-4d8f5c093765/);
  assert.match(page, /separat fra NOK-omregningen av Otellos Bemobi-post/);
  assert.doesNotMatch(page, /<h2>2Q26: 15 % → 20 %<\/h2>/);
});

test("FX investor layout contains chart modes, calculator, and historical price distribution", () => {
  assert.match(page, /waitingForOsloClose\(afterOslo\)/);
  assert.match(page, /waitingOslo \? null : displayedFxMovement/);
  assert.match(page, /chartMode === "nav"/);
  assert.match(page, /fxScenario\(spot, exposure, scenarioPct\)/);
  assert.match(page, /distribution\.spotPosition/);
  assert.match(css, /\.fxPage \.fxPrimaryGrid\s*\{\s*grid-template-columns: repeat\(2, minmax\(0, 1fr\)\)/);
});
