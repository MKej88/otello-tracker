import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const page = readFileSync(new URL("../src/FxPage.tsx", import.meta.url), "utf8");
const css = readFileSync(new URL("../src/fx-page.css", import.meta.url), "utf8");

test("BRL/NOK chart sizes its viewBox to the available width", () => {
  const chart = readFileSync(new URL("../src/DataChart.tsx", import.meta.url), "utf8");
  const chartCss = readFileSync(new URL("../src/chart.css", import.meta.url), "utf8");
  assert.match(page, /<DataChart key={range \+ mode}/);
  assert.match(chart, /ResizeObserver\(measure\)/);
  assert.match(chart, /viewBox={/);
  assert.match(chartCss, /\.dataChartSvg\s*\{[^}]*height: auto;[^}]*width: 100%;/s);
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


test("operational FX uses current report rather than a hard-coded quarter", () => {
  const card = readFileSync(new URL("../src/BemobiOperationalFxCard.tsx", import.meta.url), "utf8");
  assert.match(page, /<BemobiOperationalFxCard \/>/);
  assert.match(card, /result\.period==="3Q26"/);
  assert.match(card, /d6585680-2620-41e0-af83-4d8f5c093765/);
  assert.match(card, /Tidligere kvartalstall overføres ikke/);
  assert.match(card, /OFFICIAL_RESULT_EXPLICIT_PAIR/);
});

test("FX investor layout contains chart modes, calculator, and historical price distribution", () => {
  assert.match(page, /waitingForOsloClose\(afterOslo\)/);
  assert.match(page, /waitingOslo \? null : displayedFxMovement/);
  assert.match(page, /chartMode === "nav"/);
  assert.match(page, /fxScenario\(spot, exposure, scenarioPct\)/);
  assert.match(page, /distribution\.spotPosition/);
  assert.match(css, /\.fxPage \.fxPrimaryGrid\s*\{\s*grid-template-columns: repeat\(2, minmax\(0, 1fr\)\)/);
});


test("historical FX position prioritizes interpretation and keeps statistics expandable",()=>{
  assert.match(page,/fxHistoricalInsight\(distribution, spot, fxRefreshFailed \? null : exposure\)/);
  assert.match(page,/fxPositionEndpoints/);
  assert.match(page,/fxPositionLegend/);
  assert.match(page,/fxPositionKpis/);
  assert.match(page,/fxPositionNav/);
  assert.match(page,/<details className="fxPositionDetails"><summary>Vis detaljert statistikk/);
  assert.match(css,/\.fxPositionKpis\s*\{[^}]*grid-template-columns:repeat\(2,minmax\(0,1fr\)\)/s);
});
