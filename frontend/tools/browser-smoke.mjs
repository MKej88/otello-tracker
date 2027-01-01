import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fixtureOrigin, fixtureScript, HISTORY_PATH, BUYBACK_PATH, BRAZIL_PATH, BUYBACK_FIXTURE_DATE } from "./browser-data-fixtures.mjs";

const baseUrl = process.argv[2] ?? "http://127.0.0.1:8787/";
const chromeBin = process.env.CHROME_BIN ?? "google-chrome";
const configuredDebugPort = Number(process.env.CHROME_DEBUG_PORT ?? 9222);
if (!Number.isInteger(configuredDebugPort) || configuredDebugPort < 0 || configuredDebugPort > 65535) {
  throw new Error(`Ugyldig CHROME_DEBUG_PORT: ${process.env.CHROME_DEBUG_PORT}`);
}
const profileDir = mkdtempSync(join(tmpdir(), "otello-browser-smoke-"));
const chrome = spawn(
  chromeBin,
  [
    "--headless=new",
    "--no-sandbox",
    "--disable-gpu",
    "--disable-dev-shm-usage",
    "--disable-background-networking",
    "--disable-default-apps",
    "--disable-extensions",
    "--disable-sync",
    "--no-first-run",
    "--no-default-browser-check",
    "--window-size=1440,1200",
    "--remote-debugging-address=127.0.0.1",
    `--remote-debugging-port=${configuredDebugPort}`,
    `--user-data-dir=${profileDir}`,
    "about:blank"
  ],
  { stdio: ["ignore", "ignore", "pipe"] }
);

let chromeStderr = "";
chrome.stderr.on("data", (chunk) => {
  chromeStderr += chunk.toString();
  if (chromeStderr.length > 12000) chromeStderr = chromeStderr.slice(-12000);
});

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function stopChrome() {
  if (chrome.exitCode !== null || chrome.signalCode !== null) return;

  chrome.kill("SIGTERM");
  let deadline = Date.now() + 3000;
  while (chrome.exitCode === null && chrome.signalCode === null && Date.now() < deadline) {
    await sleep(50);
  }

  if (chrome.exitCode === null && chrome.signalCode === null) {
    chrome.kill("SIGKILL");
    deadline = Date.now() + 1000;
    while (chrome.exitCode === null && chrome.signalCode === null && Date.now() < deadline) {
      await sleep(50);
    }
  }
}

async function jsonFetch(url, init) {
  const response = await fetch(url, init);
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}: ${url}`);
  return response.json();
}

function discoverDebugPort() {
  if (configuredDebugPort > 0) return configuredDebugPort;

  try {
    const activePort = readFileSync(join(profileDir, "DevToolsActivePort"), "utf8");
    const [portLine] = activePort.trim().split(/\r?\n/);
    const port = Number(portLine);
    if (Number.isInteger(port) && port > 0 && port <= 65535) return port;
  } catch (error) {
    if (error?.code !== "ENOENT") {
      chromeStderr += `\nKunne ikke lese DevToolsActivePort: ${error}`;
    }
  }
  return null;
}

async function waitForDevtools() {
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    if (chrome.exitCode !== null || chrome.signalCode !== null) {
      throw new Error(
        `Chrome avsluttet før DevTools startet (exit=${chrome.exitCode}, signal=${chrome.signalCode}).\n${chromeStderr}`
      );
    }

    const debugPort = discoverDebugPort();
    if (debugPort) {
      try {
        await jsonFetch(`http://127.0.0.1:${debugPort}/json/version`);
        return debugPort;
      } catch {
        // Chrome may have written DevToolsActivePort just before the endpoint is ready.
      }
    }
    await sleep(200);
  }
  throw new Error(`Chrome DevTools startet ikke.\n${chromeStderr}`);
}

class CdpSession {
  constructor(url) {
    this.url = url;
    this.nextId = 1;
    this.pending = new Map();
    this.ws = null;
  }

  async connect() {
    this.ws = new WebSocket(this.url);
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("CDP WebSocket timeout")), 10000);
      this.ws.addEventListener("open", () => {
        clearTimeout(timer);
        resolve();
      }, { once: true });
      this.ws.addEventListener("error", (event) => {
        clearTimeout(timer);
        reject(event.error ?? new Error("CDP WebSocket error"));
      }, { once: true });
    });
    this.ws.addEventListener("message", (event) => {
      const message = JSON.parse(event.data);
      if (!message.id) return;
      const pending = this.pending.get(message.id);
      if (!pending) return;
      this.pending.delete(message.id);
      if (message.error) pending.reject(new Error(JSON.stringify(message.error)));
      else pending.resolve(message.result ?? {});
    });
  }

  send(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async evaluate(expression) {
    const result = await this.send("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true
    });
    if (result.exceptionDetails) {
      throw new Error(`Browser evaluation failed: ${JSON.stringify(result.exceptionDetails)}`);
    }
    return result.result?.value;
  }

  close() {
    this.ws?.close();
  }
}

async function waitFor(session, expression, label, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  let lastValue;
  while (Date.now() < deadline) {
    lastValue = await session.evaluate(expression);
    if (lastValue) return lastValue;
    await sleep(150);
  }
  const body = await session.evaluate("document.body?.innerText?.slice(0, 6000) ?? ''");
  throw new Error(`Timeout mens browser-smoke ventet på ${label}. Siste verdi: ${JSON.stringify(lastValue)}\n${body}`);
}

// A successful HTTP response may explicitly say that a financial dataset
// is unavailable. Test that exact state, never a generic loading/error screen.
async function datasetSelector(baseUrl, path, name, readySelector, emptySelector, classify) {
  const payload = await jsonFetch(new URL(path, baseUrl));
  const ready = classify(payload);
  if (typeof ready !== "boolean") {
    throw new Error(`${name}: API mangler entydig datastatus.`);
  }
  if (!ready) console.log(`${name}: API bekrefter manglende datagrunnlag; kontrollerer tomtilstand (ikke full datavisning).`);
  return ready ? readySelector : emptySelector;
}

function explicitReady(payload) {
  return typeof payload?.ready === "boolean" ? payload.ready : undefined;
}

async function clickView(session, label, heading, readySelector) {
  const clicked = await session.evaluate(`(() => {
    const button = [...document.querySelectorAll('button')].find((item) => item.textContent.trim() === ${JSON.stringify(label)});
    if (!button || button.disabled) return false;
    button.click();
    return true;
  })()`);
  if (!clicked) throw new Error(`Fant ikke aktiv navigasjonsknapp: ${label}`);

  await waitFor(
    session,
    `document.querySelector('h1')?.textContent?.trim() === ${JSON.stringify(heading)}`,
    `overskrift for ${label}`
  );
  await waitFor(
    session,
    `Boolean(document.querySelector(${JSON.stringify(readySelector)}))`,
    `ferdig investorvisning ${label}`
  );

  const body = await session.evaluate("document.body.innerText");
  for (const errorText of [
    "Kunne ikke hente investordata.",
    "Kunne ikke hente historikkdata.",
    "Kunne ikke hente tilbakekjøpsdata.",
    "Kunne ikke hente Bemobi-data.",
    "Kunne ikke hente konsensusdata.",
    "Kunne ikke hente NAV-sammensetningen.",
    "Kunne ikke hente NAV-historikk."
  ]) {
    if (body.includes(errorText)) throw new Error(`${label} viser feiltilstand: ${errorText}`);
  }
}

async function checkSensitivityLabels(session) {
  await waitFor(session, "document.querySelector('.sensitivityRangeActions button') != null", "NAV-matrise");
  await session.evaluate("document.querySelector('.sensitivityRangeActions button').click()");
  await session.evaluate(`(() => {
    const values = ["20,01", "20,03", "0,01", "1,801", "1,803", "0,001"];
    const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    document.querySelectorAll(".sensitivityRangeEditor input").forEach((input, i) => {
      setValue.call(input, values[i]);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
  })()`);
  await session.evaluate("document.querySelector('.sensitivityRangeEditor').requestSubmit()");
  await waitFor(session, "document.querySelectorAll('.sensitivityCell').length === 9", "egendefinert 3 × 3-matrise");
  const labels = await session.evaluate(`[...document.querySelectorAll(".sensitivityTable th:not(.axisCorner)")].map(th => th.textContent.trim())`);
  const last = await session.evaluate(`document.querySelector(".sensitivityTable tr:last-child td:last-child button").getAttribute("aria-label")`);
  if (labels.join("|") !== "R$ 20,01|R$ 20,02|R$ 20,03|1,801|1,802|1,803"
      || !last.startsWith("Bemobi R$ 20,03, BRL/NOK 1,803:")) {
    throw new Error(`Feil kurser i NAV-matrisen: ${labels.join(" | ")} / ${last}`);
  }
}

async function checkRichMobileViews(session) {
  // A real historical Worker response was already compared with SQLite in CI.
  // Replay that response plus two explicitly synthetic UI payloads only in a
  // fresh local test document, leaving the ordinary real-API smoke intact.
  fixtureOrigin(baseUrl);
  const buyback = await jsonFetch(new URL(BUYBACK_PATH + "?as_of_date=" + BUYBACK_FIXTURE_DATE, baseUrl));
  const script = await session.send("Page.addScriptToEvaluateOnNewDocument", {
    source: `${fixtureScript(baseUrl, buyback)}
      const RealDate = Date;
      window.testFocusNow = RealDate.parse("2026-12-31T22:59:59Z");
      window.Date = class extends RealDate {
        constructor(...args) { super(...(args.length ? args : [Date.now()])); }
        static now() { return location.hash === "#brasil" ? window.testFocusNow : RealDate.now(); }
      };
    `,
  });
  try {
    await session.send("Page.reload", {ignoreCache:true});
    await waitFor(session, "Boolean(window.__otelloTestFixtureHits) && document.readyState === 'complete'", "lokalt datarikt testdokument");
    const richViews = [
      ["historikk", "Historisk NAV-rabatt", HISTORY_PATH, ".historyAxisCard svg", ".historyKpiGrid .historyKpi", 4],
      ["tilbakekjop", "Tilbakekjøpsprogram", BUYBACK_PATH, ".buybackProgressChart svg", ".buybackHero .buybackHeroFacts > div", 2],
      ["brasil", "Brasil", BRAZIL_PATH, ".brazilRevisionTable", ".brazilDriverGrid .brazilDriverCard", 4],
    ];
    const failures = [];
    for (const width of [390, 320, 768]) {
      await session.send("Emulation.setDeviceMetricsOverride", {width,height:844,deviceScaleFactor:1,mobile:true});
      for (const [slug, heading, path, selector, cards, count] of richViews) {
        await session.evaluate("location.hash = " + JSON.stringify("#" + slug));
        await waitFor(session, `document.querySelector('h1')?.textContent?.trim() === ${JSON.stringify(heading)} &&
          Boolean(document.querySelector(${JSON.stringify(selector)})) &&
          document.querySelectorAll(${JSON.stringify(cards)}).length === ${count} &&
          window.__otelloTestFixtureHits?.[${JSON.stringify(path)}] > 0`, `datarik ${heading} ved ${width}px`);
        if (slug === "tilbakekjop") {
          await waitFor(session, `document.querySelectorAll('.buybackTempoGrid > div').length === 3 &&
            document.querySelectorAll('.buybackPriceFacts > div').length === 2 &&
            document.querySelectorAll('.buybackScenarioResults > div').length === 4 &&
            Boolean(document.querySelector('.buybackScenarioLabel input[type="number"]')) &&
            Boolean(document.querySelector('.buybackScenarioRange')) &&
            Boolean(document.querySelector('.buybackProgressChart svg .dataChartLatestDot')) &&
            document.querySelectorAll('.buybackDetail .dataChartBar').length > 0 &&
            document.querySelectorAll('.buybackForecastArchive').length === 1 &&
            document.querySelectorAll('.buybackForecastArchive .forecastWeek').length === 1 &&
            document.querySelector('.forecastWeek')?.textContent?.includes('Avstemt') &&
            document.querySelector('.buybackForecastArchive .buybackHeroFacts > div:last-child strong')?.textContent === '1 av 1' &&
            Boolean(document.querySelector('.forecastChart polygon')) &&
            !document.querySelector('.buybackBacktestChart, .buybackHistoricalValidation') &&
            Boolean(document.querySelector('.buybackProgramHistory:not(.buybackForecastArchive)')) &&
            Boolean(document.querySelector('.buybackHero [role="progressbar"]'))`,
            "datarik tilbakekjøpsgraf, pristak og NAV-kalkulator");
          await waitFor(session, `[...document.querySelectorAll('.buybackAnalysisGrid')].every(grid =>
            grid.children.length === 2 && grid.children[1].getBoundingClientRect().top >= grid.children[0].getBoundingClientRect().bottom)`,
            "ett kort per rad på smale skjermer");
          if (width === 390) {
            await session.send("Emulation.setDeviceMetricsOverride", {width:1920,height:1000,deviceScaleFactor:1,mobile:false});
            await waitFor(session, `document.querySelectorAll('.buybackAnalysisGrid').length === 4 &&
              [...document.querySelectorAll('.buybackAnalysisGrid')].every(grid => {
                const [left, right] = [...grid.children].map(card => card.getBoundingClientRect());
                const header = document.querySelector(".investorTopbar").getBoundingClientRect();
                return Math.abs(left.left - header.left) < 1 && Math.abs(right.right - header.right) < 1 &&
                  left.top === right.top && left.right < right.left && grid.scrollWidth <= grid.clientWidth + 1;
              })`, "to kort per rad på PC");
            await session.send("Emulation.setDeviceMetricsOverride", {width,height:844,deviceScaleFactor:1,mobile:true});
          }
          await session.evaluate("document.querySelector('.buybackForecastArchive button').click()");
          await waitFor(session, `document.querySelectorAll('.buybackForecastArchive .forecastWeek').length === 1 &&
            document.querySelector('.forecastWeek')?.textContent?.includes('Rekonstruert') &&
            Boolean(document.querySelector('.forecastChart svg')) &&
            !document.querySelector('.buybackForecastArchive .buybackHeroFacts, .forecastChart polygon')`,
            "historisk simulering uten prognosetreff");
          await session.evaluate("document.querySelector('.buybackForecastArchive button').click()");
          await waitFor(session, "Boolean(document.querySelector('.forecastChart polygon'))", "tilbake til prognosetreff");
        }
        if (slug === "brasil") {
          await waitFor(session, `Boolean(document.querySelector('.brazilFocusChart')) &&
            document.querySelectorAll('.brazilFocusControls select').length === 2 &&
            document.querySelectorAll('.brazilFocusPeriods button').length === 5 &&
            document.querySelectorAll('.brazilFocusChart .dataChartAxis').length >= 5 &&
            document.querySelectorAll('.brazilFocusKpis > div').length === 4 &&
            Math.abs(document.querySelector('.brazilFocusChart svg').viewBox.baseVal.width - document.querySelector('.brazilFocusChart').getBoundingClientRect().width) < 2 &&
            document.querySelectorAll('.brazilRevisionTable tbody tr').length === 4 &&
            document.querySelectorAll('.brazilRevisionTable thead th').length === 5 &&
            document.querySelectorAll('.brazilRevisionCard').length === 1 &&
            !document.querySelector('.brazilChangeCard') &&
            Boolean(document.querySelector('.brazilRevisionFx')) &&
            document.querySelector('.brazilRevisionTable tbody tr td:nth-child(4)')?.textContent.includes('Fra') &&
            document.querySelector('.brazilDriverCard:last-child')?.textContent?.includes('INFLASJON (IPCA)')`,
            "Focus-historikk, prognoserevisjoner og fire makrokort");
          await session.evaluate("document.querySelector('.brazilRevisionYears button:first-child').click()");
          await waitFor(session, "document.querySelectorAll('.brazilFocusControls select')[1].value === '2026' && document.querySelector('.brazilRevisionCard h2').textContent.includes('2026') && document.querySelector('.brazilRevisionTable tbody tr td:nth-child(2)').textContent.includes('14,50')", "prognoseår synkroniseres fra tabellen");
          await session.evaluate(`(() => { const select = document.querySelectorAll('.brazilFocusControls select')[1]; select.value='2027'; select.dispatchEvent(new Event('change',{bubbles:true})); })()`);
          await waitFor(session, "document.querySelector('.brazilRevisionYears button:last-child').getAttribute('aria-pressed') === 'true' && document.querySelector('.brazilRevisionCard h2').textContent.includes('2027') && document.querySelector('.brazilRevisionTable tbody tr td:nth-child(2)').textContent.includes('12,00')", "prognoseår synkroniseres fra grafen");
          await session.evaluate("document.querySelector('.brazilFocusChart').dispatchEvent(new KeyboardEvent('keydown',{key:'Home',bubbles:true,cancelable:true}))");
          await waitFor(session, "Boolean(document.querySelector('.brazilFocusChart .dataChartCrosshair')) && document.querySelector('.brazilFocusChart .dataChartTooltip')?.textContent?.includes('13.07.2026')", "Focus-kryss og valgt måleverdi");
          await session.evaluate("document.querySelector('.brazilFocusChart').dispatchEvent(new KeyboardEvent('keydown',{key:'End',bubbles:true,cancelable:true}))");
          await session.evaluate("document.querySelectorAll('.brazilDetailBlock').forEach(el => el.open = true)");
          await waitFor(session, "document.querySelectorAll('.brazilDetailMetric').length === 5", "fem utfylte Brasil-indikatorer");
          await waitFor(session, `document.querySelectorAll('.brazilMarketRow').length === 5 &&
            document.querySelectorAll('.brazilFiscalMetric').length === 2 &&
            document.querySelector('.brazilFiscalCard')?.textContent.includes('Primæroverskudd') &&
            document.querySelector('.brazilYieldChart')?.dataset.observationCount === '4' &&
            ['/api/brazil/market','/api/brazil/fiscal','/api/brazil/treasury-yield'].every(path => window.__otelloTestFixtureHits[path]>0)`,
            "tre supplerende Brasil-kort med utfylte syntetiske data");
          await waitFor(session, `Boolean(document.querySelector('.brazilDriverGrid + .brazilResearchGrid .brazilFocusHistory')) &&
            Boolean(document.querySelector('.brazilDriverGrid + .brazilResearchGrid .brazilRevisionCard')) &&
            Boolean(document.querySelector('.brazilDriverGrid + .brazilResearchGrid + .brazilMarketCard')) &&
            !document.querySelector('.brazilParliamentCard') &&
            !window.__otelloTestFixtureHits['/api/brazil/parliament']`, "Focus rett etter makrokortene, uten parlamentariske hendelser eller polling");
          await session.evaluate("document.querySelector('.brazilMarketCard button').click()");
          await waitFor(session, "document.querySelector('.brazilMarketCard button').getAttribute('aria-pressed') === 'true' && document.querySelector('.brazilMarketRow strong').textContent.includes('5,00')", "markedskort bytter periode");
          await session.evaluate("document.querySelector('.brazilYieldCard button').click()");
          await waitFor(session, "document.querySelector('.brazilYieldChart')?.dataset.observationCount === '3' && document.querySelector('.brazilYieldCard button').getAttribute('aria-pressed') === 'true'", "rentegraf bytter periode");
          await session.evaluate(`(() => {
            const svg = document.querySelector('.brazilYieldChart svg');
            const bounds = svg.getBoundingClientRect();
            svg.dispatchEvent(new PointerEvent('pointerdown', {
              clientX: bounds.right - 11, clientY: bounds.top + 50, pointerType: 'touch', bubbles: true,
            }));
          })()`);
          await waitFor(session, "document.querySelector('.brazilYieldChart .dataChartTooltip')?.textContent?.includes('13.08.2026') && document.querySelector('.brazilYieldChart .dataChartTooltip')?.textContent?.includes('14,60 %')", "berøring viser siste faktiske renteobservasjon");
        }
        await session.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))");
        const dimensions = await session.evaluate(`(() => ({
          viewport: document.documentElement.clientWidth,
          html: document.documentElement.scrollWidth,
          body: document.body.scrollWidth,
          main: Math.round(document.querySelector('.investorMainV2')?.getBoundingClientRect().width ?? 0)
        }))()`);
        if (Math.abs(dimensions.viewport-width)>2 || dimensions.main<=0 || dimensions.html>width+2 || dimensions.body>width+2 || dimensions.main>width+2) {
          const candidates = await session.evaluate(`(() => {
            const viewport = document.documentElement.clientWidth;
            return [...document.querySelectorAll('#main-content *')]
              .map(el => ({tag: el.tagName, classes: el.getAttribute('class') ?? '',
                right: Math.round(el.getBoundingClientRect().right),
                width: Math.round(el.getBoundingClientRect().width)}))
              .filter(el => el.right > viewport + 2)
              .sort((a,b) => b.right-a.right).slice(0,10);
          })()`);
          failures.push(`Datarik mobil-overflyt ${slug} ${width}px ${JSON.stringify(dimensions)}; kandidater: ${JSON.stringify(candidates)}`);
          console.error(failures.at(-1));
        } else {
          console.log(`Datarik mobil OK: ${slug} ${width}px ${JSON.stringify(dimensions)}`);
        }
      }
    }
    if (failures.length) throw new Error(failures.join("\\n"));
    console.log("Datarik mobilkontroll bestått: 9/9 kombinasjoner.");
    await session.evaluate(`window.testFocusNow = Date.parse("2026-12-31T23:00:00Z"); location.hash = "#historikk";`);
    await waitFor(session, "Boolean(document.querySelector('.historyAxisCard'))", "forlater Brasil før nyttårskontrollen");
    await session.evaluate(`location.hash = "#brasil";`);
    await waitFor(session, `(() => {
      const rates = [...document.querySelectorAll('.brazilRatePath > div')];
      const years = document.querySelectorAll('.brazilFocusControls select')[1]?.options;
      return rates[1]?.querySelector('small')?.textContent === '2027E'
        && rates[1]?.querySelector('strong')?.textContent.includes('12,00')
        && rates[2]?.querySelector('small')?.textContent === '2028E'
        && rates[2]?.querySelector('strong')?.textContent === '–'
        && Array.from(years ?? [], option => option.value).join(',') === '2027,2028';
    })()`, "Focus beholder riktig prognoseår etter nyttår i Oslo");
  } finally {
    await session.send("Emulation.clearDeviceMetricsOverride");
    await session.send("Page.removeScriptToEvaluateOnNewDocument", {identifier:script.identifier});
  }
}

async function checkFxExposureAtCurrentRate(session) {
  const script = await session.send("Page.addScriptToEvaluateOnNewDocument", {source: `
    const originalFetch = window.fetch.bind(window);
    window.fetch = async (url, init) => {
      if (url === "/api/dashboard/summary") return Response.json({
        ready: true, bmob3_price: 20, bemobi_shares: 10000000, brl_nok: 1.79, bemobi_value_mnok: 358
      });
      if (url === "/api/fx/dashboard") return Response.json({
        ready: true, current: {source: "EXCHANGERATE_DEV", brl_nok: 1.81}, series: []
      });
      return originalFetch(url, init);
    };
  `});
  try {
    await session.evaluate("history.replaceState(null, '', '#brl-nok')");
    await session.send("Page.reload", {ignoreCache: true});
    await waitFor(session, "document.querySelector('.fxTable tr.current')?.textContent.includes('362 MNOK')", "Bemobi-verdi ved dagens kurs");
    const headline = await session.evaluate("document.querySelector('.fxExposureHeadline strong').textContent");
    if (headline !== "362 MNOK") throw new Error(`Bemobi-posten viser ${headline} ved dagens verdi på 362 MNOK`);
  } finally {
    await session.send("Page.removeScriptToEvaluateOnNewDocument", {identifier: script.identifier});
  }
}

async function checkNavAfterResume(session) {
  const script = await session.send("Page.addScriptToEvaluateOnNewDocument", {source: `
    localStorage.removeItem("otello.dashboard.bootstrap.v3");
    const originalFetch = window.fetch.bind(window);
    window.fetch = async (url, init) => {
      if (url === "/api/dashboard/bootstrap") return Response.json({
        economic: {ready: true, nav_per_share: 19.25}, summary: {}, quotes: {}, buyback: {}, events: {}
      });
      if (url === "/api/dashboard/economic") return Response.json({ready: true, nav_per_share: 19.37});
      return originalFetch(url, init);
    };
  `});
  try {
    await session.send("Page.reload", {ignoreCache: true});
    await waitFor(session, "document.querySelector('.overviewNavCardV3 h2')?.textContent.includes('19,25')", "første NAV");
    await session.evaluate("document.dispatchEvent(new Event('visibilitychange'))");
    await waitFor(session, "document.querySelector('.overviewNavCardV3 h2')?.textContent.includes('19,37')", "oppdatert NAV");
    await clickView(session, "NAV", "NAV", ".navHeadline");
    await waitFor(session, "document.querySelector('.navHeadline h2')?.textContent.includes('19,37')", "oppdatert NAV etter sidebytte");
  } finally {
    await session.send("Page.removeScriptToEvaluateOnNewDocument", {identifier: script.identifier});
  }
}

async function checkOverviewNavInitialFailure(session) {
  // A cached bootstrap or the dedicated endpoint can each supply NAV.
  await session.send("Network.enable");
  await session.send("Network.setBlockedURLs", {urls: ["*/api/dashboard/bootstrap*", "*/api/dashboard/economic*"]});
  try {
    await session.evaluate("localStorage.removeItem('otello.dashboard.bootstrap.v3'); history.replaceState(null, '', '#oversikt')");
    await session.send("Page.reload", {ignoreCache: true});
    await waitFor(session, `document.querySelector('.overviewNavCardV3 h2')?.textContent.includes('Utilgjengelig')
      && !document.querySelector('.overviewNavCardV3 [aria-busy="true"]')`, "utilgjengelig NAV ved første henting");
  } finally {
    await session.send("Network.setBlockedURLs", {urls: []});
  }
}

async function checkDirectNavPair(session) {
  const script = await session.send("Page.addScriptToEvaluateOnNewDocument", {source: `
    localStorage.removeItem("otello.dashboard.bootstrap.v3");
    const fixture = (price) => ({
      summary: {
        ready: true, otec_price: price, bmob3_price: 20, brl_nok: 2,
        bemobi_shares: 10e6, shares_outstanding: 50e6, nav_per_share: 24.5,
      },
      economic: {
        ready: true, otec_price: price, nav_per_share: 24.5, shares_outstanding: 50e6,
        option: {option_count: 0, strike_nok: 0, nav_before_option_per_share_nok: 24.5},
        cash_bridge: {estimated_cash_mnok: 100, cash_per_share_nok: 2},
      },
    });
    const fresh = fixture(18);
    const older = fixture(16);
    const useReserve = location.search === "?startup_fixture=reserve";
    const originalFetch = window.fetch.bind(window);
    window.fetch = async (url, init) => {
      if (url === "/api/dashboard/bootstrap") {
        await new Promise(resolve => setTimeout(resolve, 1050));
        return useReserve
          ? new Response(null, {status: 503})
          : Response.json({...fresh, quotes: {}, buyback: {}, events: {}});
      }
      if (url === "/api/dashboard/nav-pair") {
        return useReserve ? Response.json(older) : new Response(null, {status: 503});
      }
      if (url === "/api/dashboard/summary") return Response.json(older.summary);
      if (url === "/api/dashboard/economic") {
        await new Promise(resolve => setTimeout(resolve, 600));
        return Response.json(older.economic);
      }
      if (url === "/api/bemobi/dashboard") return Response.json({ready: true});
      if (url === "/api/buybacks/dashboard") {
        return Response.json({ready: true, program: {remaining_shares: 10000, max_price_nok: 25}});
      }
      return originalFetch(url, init);
    };
  `});
  try {
    for (const [mode, price, upside] of [["bootstrap", 18, "+36,1 %"], ["reserve", 16, "+53,1 %"]]) {
      for (const route of ["nav-sensitivitet", "cash"]) {
        const path = `/?startup_fixture=${mode}#${route}`;
        await session.evaluate(`history.replaceState(null, '', ${JSON.stringify(path)})`);
        await session.send("Page.reload", {ignoreCache: true});
        const displayed = await waitFor(session, route === "cash" ? `
          (() => {
            const quote = document.querySelector('.cashAssumptionRows strong');
            const input = document.querySelectorAll('.cashControls input')[1];
            return quote && input ? [quote.textContent, input.value] : null;
          })()
        ` : `
          (() => {
            const values = [...document.querySelectorAll('.sensitivityKpi strong')];
            return values.length ? [values[1], values[0], values[3]].map(value => value.textContent) : null;
          })()
        `, `snapshot for ${route} (${mode})`);
        const expected = route === "cash"
          ? [`${price},00 kr`, String(price)]
          : ["24,50 kr", `${price},00 kr`, upside];
        if (JSON.stringify(displayed) !== JSON.stringify(expected)) {
          throw new Error(`Snapshot for ${route} (${mode}): ${JSON.stringify(displayed)}; forventet ${JSON.stringify(expected)}`);
        }
      }
    }
  } finally {
    await session.send("Page.removeScriptToEvaluateOnNewDocument", {identifier: script.identifier});
    await session.evaluate("history.replaceState(null, '', '/' + location.hash)");
  }
}

async function checkNavPeriodFailure(session) {
  const script = await session.send("Page.addScriptToEvaluateOnNewDocument", {source: `
    const originalFetch = window.fetch.bind(window);
    window.fetch = async (url, init) => {
      if (url === "/api/dashboard/economic") return Response.json({
        ready: true, nav_per_share: 19.25, composition_ready: true,
        composition: [{key: "bemobi", label: "Bemobi", amount_mnok: 962.5, per_share_nok: 19.25}]
      });
      if (url === "/api/dashboard/nav-periods") return Response.json({ready: false, periods: {}});
      if (url === "/api/dashboard/discount-history?days=31&max_points=72") return new Response(null, {status: 503});
      if (String(url).startsWith("/api/dashboard/discount-history?")) return Response.json({estimated: {ready: false}});
      return originalFetch(url, init);
    };
  `});
  try {
    await session.evaluate("history.replaceState(null, '', '#nav')");
    await session.send("Page.reload", {ignoreCache: true});
    await waitFor(session, `document.querySelector('.compositionCard .compositionTable')
      && document.querySelector('.navDriversCard .dataNotice')?.textContent.includes('Kunne ikke hente NAV-historikk')`,
      "hentefeil for 1 M med tilgjengelig NAV-sammensetning");
    await session.evaluate("[...document.querySelectorAll('.navDriversCard button')].find(b => b.textContent === '3 M').click()");
    await waitFor(session, "document.querySelector('.navDriversCard .dataNotice')?.textContent.includes('Venter på nok historiske NAV-observasjoner')",
      "manglende observasjoner etter bytte til 3 M");
  } finally {
    await session.send("Page.removeScriptToEvaluateOnNewDocument", {identifier: script.identifier});
  }
}

async function checkNewsInitialFailure(session) {
  // Reload to clear the navigation cache, then fail only the news API.
  await session.send("Network.enable");
  await session.send("Network.setBlockedURLs", {urls: ["*/api/news-events*"]});
  try {
    await session.evaluate("history.replaceState(null, '', '#nyheter')");
    await session.send("Page.reload", {ignoreCache: true});
    await waitFor(session, `document.querySelector('h1')?.textContent === "Nyheter og hendelser"
      && Boolean(document.querySelector('.investorTopbarStatus.stale'))`, "feil ved første nyhetshenting");
    const failed = await session.evaluate(`Boolean(document.querySelector('.resourceNotice[role="alert"]'))
      && !document.querySelector('.loadingPlaceholderNews, .loadingPlaceholderCalendar, .newsStaleNote')
      && !document.querySelector('.investorTopbarStatus').textContent.includes('viser siste')`);
    if (!failed) throw new Error("Nyheter må vise hentefeil uten å påstå at tidligere data vises.");
  } finally {
    await session.send("Network.setBlockedURLs", {urls: []});
  }
}

async function checkCashWithoutMandate(session) {
  await session.send("Network.enable");
  await session.send("Network.setBlockedURLs", {urls: ["*/api/buybacks/dashboard*"]});
  try {
    await session.evaluate("history.replaceState(null, '', '#cash')");
    await session.send("Page.reload", {ignoreCache: true});
    await waitFor(session, `Boolean(document.querySelector('.cashModelValue')) &&
      document.querySelector('.cashPage').textContent.includes('Tilbakekjøpsdata er midlertidig utilgjengelige')`,
      "kontantbeholdning uten tilgjengelige tilbakekjøpsdata");
    if (await session.evaluate("Boolean(document.querySelector('.cashBuybackConclusion, .cashControls'))")) {
      throw new Error("Cash viser kjøpskapasitet uten kjent mandat.");
    }
  } finally {
    await session.send("Network.setBlockedURLs", {urls: []});
  }
}

async function checkTopbarMidnight(session) {
  const script = await session.send("Page.addScriptToEvaluateOnNewDocument", {source: `
    const originalFetch = window.fetch.bind(window);
    window.fetch = (url, init) => String(url).endsWith("/api/news-events")
      ? Promise.resolve(Response.json({ready:true, news:[], events:[],
          freshness:{checked_at:"2026-09-28T21:30:00Z"}}))
      : originalFetch(url, init);
    const RealDate = Date;
    window.testNow = RealDate.parse("2026-09-28T21:59:40Z");
    window.Date = class extends RealDate {
      constructor(...args) { super(...(args.length ? args : [window.testNow])); }
      static now() { return window.testNow; }
    };
    const interval = window.setInterval.bind(window);
    window.setInterval = (fn, ms, ...args) => interval(fn, ms === 60000 ? 100 : ms, ...args);
  `});
  try {
    await session.send("Page.reload", {ignoreCache:true});
    await waitFor(session, "window.testNow && document.readyState === 'complete'", "testklokke");
    await session.evaluate("location.hash = '#nyheter'");
    const label = "document.querySelector('.investorTopbarStatus strong')?.textContent";
    await waitFor(session, label + " === 'Sist kontrollert i dag kl. 23:30'", "før midnatt");
    await session.evaluate("window.testNow += 310000");
    await waitFor(session, label + " === 'Sist kontrollert i går kl. 23:30'", "etter midnatt", 3000);
  } finally {
    await session.send("Page.removeScriptToEvaluateOnNewDocument", {identifier:script.identifier});
  }
}

async function main() {
  const debugPort = await waitForDevtools();
  const page = await jsonFetch(
    `http://127.0.0.1:${debugPort}/json/new?${encodeURIComponent(baseUrl)}`,
    { method: "PUT" }
  );
  const session = new CdpSession(page.webSocketDebuggerUrl);
  await session.connect();
  await session.send("Runtime.enable");
  await session.send("Page.enable");

  await waitFor(
    session,
    "document.readyState === 'complete' && document.querySelector('.overviewV3 .overviewNavCardV3 h2')?.textContent?.includes('kr')",
    "vellykket innlasting av NAV"
  );

  const overviewLabels = await session.evaluate(`(() => ({
    topbar: document.querySelector('.investorTopbar')?.innerText ?? '',
    kpis: [...document.querySelectorAll('.overviewDriverGrid .overviewDriverCard .label')].map((item) => item.textContent?.trim())
  }))()`);
  if (overviewLabels.topbar.includes("OTELLO / BEMOBI") || overviewLabels.topbar.includes("ESTIMERT NAV")) {
    throw new Error(`Gamle globale NAV-etiketter er fortsatt synlige: ${JSON.stringify(overviewLabels)}`);
  }
  if (["BEMOBI", "BRL/NOK", "TILBAKEKJØP"].some((label) => !overviewLabels.kpis.includes(label))) {
    throw new Error(`Oversiktskortene er ikke oppdatert: ${JSON.stringify(overviewLabels.kpis)}`);
  }

  const accessibility = await session.evaluate(`(() => ({
    skipTarget: document.querySelector('.skipLink')?.getAttribute('href'),
    mainFocusable: document.querySelector('#main-content')?.getAttribute('tabindex'),
    activePage: document.querySelector('[aria-current="page"]')?.textContent?.trim()
  }))()`);
  if (accessibility.skipTarget !== "#main-content" || accessibility.mainFocusable !== "-1") {
    throw new Error(`Hoppelenken peker ikke til fokuserbart hovedinnhold: ${JSON.stringify(accessibility)}`);
  }
  if (accessibility.activePage !== "Oversikt") {
    throw new Error(`Aktiv meny er ikke tilgjengelig markert: ${JSON.stringify(accessibility)}`);
  }

  await session.send("Emulation.setDeviceMetricsOverride", {
    width: 390,
    height: 844,
    deviceScaleFactor: 1,
    mobile: true
  });
  const mobileNavigationVisible = await session.evaluate(`(() => {
    const button = document.querySelector('.mobileMenuButton');
    const desktop = document.querySelector('.desktopSidebar');
    return button && button.getBoundingClientRect().height > 0
      && getComputedStyle(button).display !== 'none'
      && desktop && getComputedStyle(desktop).display === 'none';
  })()`);
  if (!mobileNavigationVisible) throw new Error("Mobilmeny-knappen er skjult eller desktopmenyen er synlig på mobil.");
  await session.evaluate("document.querySelector('.mobileMenuButton')?.click()");
  await waitFor(
    session,
    "Boolean(document.querySelector('.mobileMenuPanel')) && document.querySelectorAll('.mobileMenuPanel .navItem').length === 12",
    "alle tolv sider i mobilmenyen"
  );
  await session.evaluate("document.querySelector('.mobileMenuClose')?.click()");
  await waitFor(session, "!document.querySelector('.mobileMenuPanel')", "lukket mobilmeny");
  await session.send("Emulation.clearDeviceMetricsOverride");

  await clickView(session, "Oversikt", "Otello investoroversikt", ".overviewHeroGrid");
  await waitFor(session, `(() => {
    const rows = document.querySelectorAll('.overviewNavRefreshInfo .overviewMarketState[data-state]');
    return rows.length === 3 && [...rows].every(row => row.textContent.trim().length > 0);
  })()`, "markedsstatus for Oslo Børs, B3 og BRL/NOK i kursseksjonen");
  await waitFor(session, `(() => {
    const flags = document.querySelectorAll('.overviewMarketStatus .overviewMarketFlag');
    return flags.length === 2 && [...flags].every(flag => flag.complete && flag.naturalWidth > 0);
  })()`, "flaggikoner som er lastet inn for Oslo Børs og B3");
  // An extra pixel on promotion from the measuring row can cause React to
  // oscillate between two row counts and unmount the whole dashboard.
  const calendarStable = await session.evaluate(`(async () => {
    const info = document.querySelector('.overviewNavRefreshInfo');
    const original = info.style.paddingBottom;
    try {
      for (let px = 0; px <= 48; px++) {
        info.style.paddingBottom = px + 'px';
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        if (!info.isConnected || !document.querySelector('.overviewNavCardV3 h2')?.textContent.includes('kr')) return false;
      }
      return true;
    } finally {
      info.style.paddingBottom = original;
    }
  })()`);
  if (!calendarStable) throw new Error("Forsiden forsvant ved endring av kalenderhøyde.");
  await clickView(session, "NAV", "NAV", ".compositionTable");
  const navRoute = await session.evaluate("({ hash: location.hash, title: document.title })");
  if (navRoute.hash !== "#nav" || navRoute.title !== "NAV | Otello") {
    throw new Error(`NAV-rute eller sidetittel er feil: ${JSON.stringify(navRoute)}`);
  }
  // Clicking the logo must navigate home from another view on both layouts.
  for (const mobile of [false, true]) {
    if (mobile) {
      await session.send("Emulation.setDeviceMetricsOverride", {
        width: 390, height: 844, deviceScaleFactor: 1, mobile: true
      });
    }
    const brandSelector = mobile ? ".mobileNavigationBar .brandLink" : ".desktopSidebar .brandLink";
    const clicked = await session.evaluate(`(() => {
      const link = document.querySelector(${JSON.stringify(brandSelector)});
      if (!(link instanceof HTMLAnchorElement) || link.getAttribute('href') !== '#oversikt'
        || link.getBoundingClientRect().height === 0) return false;
      link.click();
      return true;
    })()`);
    if (!clicked) throw new Error(`Fant ikke klikkbar logo: ${brandSelector}`);
    await waitFor(session, "location.hash === '#oversikt' && document.querySelector('h1')?.textContent === 'Otello investoroversikt' && Boolean(document.querySelector('.overviewHeroGrid'))", "oversikt via logo");
    if (mobile) await session.send("Emulation.clearDeviceMetricsOverride");
    await clickView(session, "NAV", "NAV", ".compositionTable");
  }
  // The deterministic fixture may legitimately have no eligible estimated
  // history. Verify the exact UI request, rather than requiring a chart for
  // data that the API explicitly reports unavailable.
  const historyPayload = await jsonFetch(new URL("/api/dashboard/discount-history?days=365&max_points=72", baseUrl));
  const history = historyPayload.estimated;
  if (typeof history?.ready !== "boolean" || (history.ready && !history.statistics)) {
    throw new Error("Historikk-API mangler gyldig estimert historikkstatus.");
  }
  const historyReadySelector = history.ready
    ? ".historyV2 .historyAxisCard"
    : ".historyV2 .resourceNotice.empty";
  await clickView(session, "Historikk", "Historisk NAV-rabatt", historyReadySelector);
  if (!history.ready) {
    const emptyNotice = await session.evaluate("document.querySelector('.historyV2 .resourceNotice.empty')?.textContent");
    if (!emptyNotice?.includes("ikke nok kildebelagt historikk")) {
      throw new Error("Historikkens tomtilstand samsvarer ikke med API.");
    }
    console.log("Historikk: API bekrefter utilstrekkelig datagrunnlag; tomtilstand kontrollert (ikke graf).");
  }
  const buybackSelector = await datasetSelector(baseUrl, "/api/buybacks/dashboard",
    "Tilbakekjøpsprogram", ".buybackPage", ".buybackNotice",
    (payload) => payload?.ready === true ? true
      : payload?.ready === false && payload.status === "NO_ACTIVE_PROGRAM" ? false : undefined);
  const bemobiSelector = await datasetSelector(baseUrl, "/api/bemobi/dashboard",
    "Bemobi", ".bemobiPage", ".bemobiNotice", explicitReady);
  const consensusSelector = await datasetSelector(baseUrl, "/api/bemobi/consensus",
    "Konsensus", ".consensusPage", ".consensusNotice", explicitReady);
  const fxSelector = await datasetSelector(baseUrl, "/api/fx/dashboard",
    "BRL/NOK", ".fxPage", ".fxError", explicitReady);
  const brazilSelector = await datasetSelector(baseUrl, "/api/brazil/dashboard",
    "Brasil", ".brazilPage", ".brazilError", (payload) =>
      payload?.snapshot_unavailable === true ? false
        : payload && typeof payload === "object" && !Array.isArray(payload) && payload.as_of_date ? true : undefined);
  await clickView(session, "Tilbakekjøpsprogram", "Tilbakekjøpsprogram", buybackSelector);
  if (buybackSelector === ".buybackNotice") {
    const notice = await session.evaluate("document.querySelector('.buybackNotice')?.textContent");
    if (!notice?.includes("NO_ACTIVE_PROGRAM")) throw new Error("Tilbakekjøpsstatus samsvarer ikke med API.");
  }
  await clickView(session, "Bemobi", "Bemobi", bemobiSelector);
  await clickView(session, "Konsensus", "Konsensus", consensusSelector);
  await clickView(session, "Nyheter", "Nyheter og hendelser", ".newsEventsPage");
  await clickView(session, "Datakvalitet", "Datakvalitet", ".dataQualityPage");

  // Check all twelve investor routes at narrow phone and tablet widths.
  // Scrollable data tables are permitted, but the page itself must not overflow.
  const mobileViews = [
    ["oversikt","Otello investoroversikt",".overviewV3"],
    ["nav","NAV",".navV2 .compositionTable"],
    ["nav-sensitivitet","NAV-sensitivitet",".sensitivityPage"],
    ["historikk","Historisk NAV-rabatt",historyReadySelector],
    ["tilbakekjop","Tilbakekjøpsprogram",buybackSelector],
    ["cash","Cash & kapitalallokering",".cashPage"],
    ["bemobi","Bemobi",bemobiSelector],
    ["brl-nok","BRL/NOK",fxSelector],
    ["brasil","Brasil",brazilSelector],
    ["konsensus","Konsensus",consensusSelector],
    ["nyheter","Nyheter og hendelser",".newsEventsPage"],
    ["datakvalitet","Datakvalitet",".dataQualityPage"],
  ];
  const mobileLayoutFailures = [];
  for (const width of [390, 320, 768]) {
    await session.send("Emulation.setDeviceMetricsOverride", {
      width, height: 844, deviceScaleFactor: 1, mobile: true
    });
    for (const [slug, heading, readySelector] of mobileViews) {
      await session.evaluate(`location.hash = ${JSON.stringify("#" + slug)}`);
      await waitFor(
        session,
        `document.querySelector('h1')?.textContent?.trim() === ${JSON.stringify(heading)}`,
        `mobilrute ${heading} ved ${width}px`
      );
      await waitFor(
        session,
        `Boolean(document.querySelector(${JSON.stringify(readySelector)})) && !document.querySelector('.loadingPlaceholderPage')`,
        `ferdig mobilvisning ${heading} ved ${width}px`
      );
      if (slug === "nav-sensitivitet" && width === 390) await checkSensitivityLabels(session);
      if (slug === "tilbakekjop" && buybackSelector === ".buybackNotice") {
        const notice = await session.evaluate("document.querySelector(\'.buybackNotice\')?.textContent");
        if (!notice?.includes("NO_ACTIVE_PROGRAM")) throw new Error(`Tilbakekjøpsstatus samsvarer ikke med API ved ${width}px.`);
      }
      if (slug === "brl-nok" && fxSelector === ".fxPage") {
        await waitFor(session, `Boolean(document.querySelector('.fxHistoricalPositionCard')) &&
          document.querySelectorAll('.fxPositionKpis > div').length === 4 &&
          Boolean(document.querySelector('.fxPositionNav')) &&
          document.querySelector('.fxPositionDetails')?.open === false`, "historisk valutaposisjon med NAV-scenario og skjulte detaljer");
        await session.evaluate("document.querySelector('.fxPositionDetails summary').click()");
        await waitFor(session, "document.querySelector('.fxPositionDetails').open && document.querySelectorAll('.fxPositionDetails .fxPositionRows > div').length === 6", "detaljert valutastatistikk");
        await session.evaluate("document.querySelector('.fxPositionDetails summary').click()");
      }
      if (slug === "historikk") {
        const historyError = await session.evaluate("Boolean(document.querySelector(\'.historyV2 .resourceNotice.error\'))");
        if (historyError) throw new Error(`Historikk viser innlastingsfeil ved ${width}px.`);
      }
      const dimensions = await session.evaluate(`(() => ({
        viewport: document.documentElement.clientWidth,
        html: document.documentElement.scrollWidth,
        body: document.body.scrollWidth,
        main: Math.round(document.querySelector('.investorMainV2')?.getBoundingClientRect().width ?? 0)
      }))()`);
      if (Math.abs(dimensions.viewport - width) > 2 || dimensions.main <= 0 || dimensions.html > width + 2 || dimensions.body > width + 2 || dimensions.main > width + 2) {
        const overflowCandidates = await session.evaluate(`(() => {
          const viewport = document.documentElement.clientWidth;
          return [...document.querySelectorAll('#main-content *')]
            .map(el => ({tag: el.tagName, classes: el.getAttribute('class') ?? '',
              right: Math.round(el.getBoundingClientRect().right),
              width: Math.round(el.getBoundingClientRect().width)}))
            .filter(el => el.right > viewport + 2)
            .sort((a, b) => b.right - a.right)
            .slice(0, 10);
        })()`);
        const message = `Horisontal mobil-overflyt på ${heading} ved ${width}px: ${JSON.stringify(dimensions)}; kandidater: ${JSON.stringify(overflowCandidates)}`;
        mobileLayoutFailures.push(message);
        console.error(message);
      } else {
        console.log(`Mobil OK: ${slug} ${width}px ${JSON.stringify(dimensions)}`);
      }
    }
  }
  await session.send("Emulation.clearDeviceMetricsOverride");

  if (mobileLayoutFailures.length) {
    throw new Error(`Mobilkontroll feilet i ${mobileLayoutFailures.length} kombinasjoner:\n${mobileLayoutFailures.join("\n")}`);
  }
  console.log("Mobilvisning kontrollert for alle 12 sider ved 320, 390 og 768 px.");
  console.log("Browser-smoke bestått for Oversikt, NAV, Historikk, Tilbakekjøpsprogram, Bemobi, Konsensus, Nyheter og Datakvalitet.");
  await checkRichMobileViews(session);
  await checkNavPeriodFailure(session);
  await checkNewsInitialFailure(session);
  await checkDirectNavPair(session);
  await checkCashWithoutMandate(session);
  await checkOverviewNavInitialFailure(session);
  await checkNavAfterResume(session);
  await checkFxExposureAtCurrentRate(session);
  await checkTopbarMidnight(session);
  session.close();
}

try {
  await main();
} finally {
  await stopChrome();
  try {
    rmSync(profileDir, {
      recursive: true,
      force: true,
      maxRetries: 8,
      retryDelay: 100
    });
  } catch (error) {
    if (["ENOTEMPTY", "EBUSY", "EPERM"].includes(error?.code)) {
      console.warn(`Kunne ikke rydde midlertidig Chrome-profil ${profileDir}: ${error.code}`);
    } else {
      throw error;
    }
  }
}
