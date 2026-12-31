/**
 * Production-only synthetic monitoring. No client telemetry or UI dependencies.
 * Runs in GitHub Actions with a fresh headless Chrome profile per route.
 */
import { spawn } from "node:child_process";
import { appendFileSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { performance } from "node:perf_hooks";
import { screenState } from "./performance-screen-state.mjs";
import { median, classifiedApiSamples } from "./performance-trend-core.mjs";
import { cloudflareColo, watchUndiciRequest, originPeerComparison } from "./api-network-phases.mjs";
import { slowTraceCandidates } from "./trace-candidates.mjs";
import { summarizeCpuProfile } from "./cpu-profile-summary.mjs";
import { parseBrazilServerTiming, parseNavHistoryServerTiming, parseOtelloOriginTiming, parseWorkerFetchTiming, parseFxServerTiming } from "./server-timing.mjs";
import {
  API_PROBE_INTERVAL_MS, classifyColdFailure, createApiDiagnostics,
  fetchWithRateLimitRetry, isRateLimitError, isTimeoutError, parseHealthD1Timing, probeColdWithRetry, removeBrowserProfile, retryOnTimeout, withBrowserCleanup,
} from "./performance-diagnostics.mjs";

const base = new URL(process.env.OTELLO_SITE_URL || "https://otellotracker.com/");
const chromeBin = process.env.CHROME_BIN || "google-chrome";
const reportPath = process.env.PERF_REPORT_PATH || "performance-report.json";
const probeRegion = process.env.OTELLO_PROBE_REGION || "github-hosted";
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** All 12 investor views, with a DOM marker that is only present when
 * the main content has actually rendered (not only the navigation shell).
 */
const ROUTES = [
  { label: "Oversikt", hash: "#oversikt", heading: "Otello investoroversikt", selector: ".overviewV3 .overviewNavCard h2", kind: "price" },
  { label: "NAV", hash: "#nav", heading: "NAV", selector: ".navV2 .estimatedHero h2", kind: "price" },
  { label: "NAV-sensitivitet", hash: "#nav-sensitivitet", heading: "NAV-sensitivitet", selector: ".sensitivityPage .sensitivityMatrixCard" },
  { label: "Historikk", hash: "#historikk", heading: "Historisk NAV-rabatt", selector: ".historyV2 .historyAxisCard" },
  { label: "Tilbakekjøpsprogram", hash: "#tilbakekjop", heading: "Tilbakekjøpsprogram", selector: ".buybackPage .buybackHero" },
  { label: "Cash", hash: "#cash", heading: "Cash & kapitalallokering", selector: ".cashPage .cashHero" },
  { label: "Bemobi", hash: "#bemobi", heading: "Bemobi", selector: ".bemobiPage .bemobiCleanHero" },
  { label: "BRL/NOK", hash: "#brl-nok", heading: "BRL/NOK", selector: ".fxPage .fxHero" },
  { label: "Brasil", hash: "#brasil", heading: "Brasil", selector: ".brazilPage .brazilInvestorHero" },
  { label: "Konsensus", hash: "#konsensus", heading: "Konsensus", selector: ".consensusPage .consensusHero" },
  { label: "Nyheter", hash: "#nyheter", heading: "Nyheter og hendelser", selector: ".newsEventsPage .newsHero", kind: "news" },
  { label: "Datakvalitet", hash: "#datakvalitet", heading: "Datakvalitet", selector: ".dataQualityPage .qualityTrustHero", kind: "quality" },
];

function assertRouteCatalog() {
  const uniqueHashes = new Set(ROUTES.map((route) => route.hash));
  if (ROUTES.length !== 12 || uniqueHashes.size !== ROUTES.length) {
    throw new Error("The synthetic route catalogue must cover all 12 views without duplicates");
  }
}
assertRouteCatalog();

if (base.protocol !== "https:" && base.hostname !== "127.0.0.1") {
  throw new Error("Synthetic performance tests require HTTPS or local loopback.");
}

function rounded(ms) {
  return Math.round(ms);
}

/** Fetch timing to headers (approx. externally observed TTFB) and full body. */
let nextApiRequestAt = 0;

/** Limit the aggregate request rate, including retries, across API endpoints. */
async function paceApiRequest() {
  const remaining = nextApiRequestAt - Date.now();
  if (remaining > 0) await sleep(remaining);
  nextApiRequestAt = Date.now() + API_PROBE_INTERVAL_MS;
}

/** The wait/retry duration is intentionally excluded from response-time samples. */
async function probeApi(path) {
  const samples = [];
  let rateLimitedAttempts = 0;
  let timeoutRetries = 0;
  for (let i = 0; i < 3; i++) {
    // Retry a single time if either the fetch or its body hits the deadline.
    // Only the final, successful HTTP attempt contributes to timing samples.
    const retried = await retryOnTimeout(async () => {
      let started;
      let requestStartedAt = null;
      let transport = null;
      try {
        const { response, rateLimitedAttempts: limited } = await fetchWithRateLimitRetry(
          new URL(path, base), {
            beforeAttempt: paceApiRequest,
            fetchFn: (...args) => {
              // Every attempt has its own trace; 429 attempts must never
              // contaminate the timings of the eventual successful request.
              transport?.close();
              started = performance.now();
              requestStartedAt = new Date().toISOString();
              transport = watchUndiciRequest(args[0]);
              return fetch(...args);
            },
          },
        );
        rateLimitedAttempts += limited;
        const headersMs = rounded(performance.now() - started);
        if (!response.ok) throw new Error("HTTP " + response.status + " for " + path);
        const bytes = (await response.arrayBuffer()).byteLength;
        const totalMs = rounded(performance.now() - started);
        const ray = response.headers.get("cf-ray");
        return {
          headersMs, totalMs, bytes, status: response.status,
          requestStartedAt,
          cfCacheStatus: response.headers.get("cf-cache-status") || "ikke oppgitt",
          cfColo: cloudflareColo(ray),
          // Retained for targeted Cloudflare support correlation; never print
          // raw response/request headers or user-data in the log.
          cfRay: typeof ray === "string" && /^[0-9a-f]{8,32}-[a-z]{3}$/i.test(ray)
            ? ray : null,
          transport: transport?.snapshot(started) ?? null,
          ageSeconds: Number(response.headers.get("age")) || 0,
          workerTiming: parseWorkerFetchTiming(response.headers.get("server-timing")),
          serverTiming: path === "/api/brazil/dashboard"
            ? parseBrazilServerTiming(response.headers.get("server-timing")) : null,
          healthD1Ms: path === "/api/health"
            ? parseHealthD1Timing(response.headers.get("server-timing")) : null,
          navHistoryTiming: new URL(path, base).pathname === "/api/dashboard/discount-history"
            ? parseNavHistoryServerTiming(response.headers.get("server-timing")) : null,
          originTiming: [
            "/api/bemobi/dashboard", "/api/bemobi/consensus", "/api/buybacks/dashboard",
          ].includes(path) ? parseOtelloOriginTiming(response.headers.get("server-timing")) : null,
          fxTiming: path === "/api/fx/dashboard"
            ? parseFxServerTiming(response.headers.get("server-timing")) : null,
        };
      } finally {
        transport?.close();
      }
    });
    samples.push(retried.value);
    timeoutRetries += retried.timeoutRetries;
  }
  const classified = classifiedApiSamples({
    sampleTotalMs: samples.map((sample) => sample.totalMs),
    cfCacheStatus: samples.map((sample) => sample.cfCacheStatus),
  });
  return {
    endpoint: path,
    firstUncachedMs: classified.firstUncachedMs,
    uncachedMedianMs: classified.uncachedMedianMs,
    hitMedianMs: classified.hitMedianMs,
    medianHeadersMs: median(samples.map((sample) => sample.headersMs)),
    medianTotalMs: median(samples.map((sample) => sample.totalMs)),
    maxTotalMs: Math.max(...samples.map((sample) => sample.totalMs)),
    firstSampleTotalMs: samples[0].totalMs,
    sampleTotalMs: samples.map((sample) => sample.totalMs),
    sampleStartedAt: samples.map((sample) => sample.requestStartedAt),
    cacheHitMedianMs: median(samples.filter((sample) =>
      sample.cfCacheStatus === "HIT").map((sample) => sample.totalMs)),
    responseBytes: samples.at(-1).bytes,
    cfCacheStatus: samples.map((sample) => sample.cfCacheStatus),
    cfColo: samples.map((sample) => sample.cfColo),
    cfRay: samples.map((sample) => sample.cfRay),
    transport: samples.map((sample) => sample.transport),
    sampleHeadersMs: samples.map((sample) => sample.headersMs),
    ageSeconds: samples.map((sample) => sample.ageSeconds),
    workerTiming: samples.map((sample) => sample.workerTiming),
    ...(path === "/api/brazil/dashboard"
      ? { serverTiming: samples.map((sample) => sample.serverTiming) } : {}),
    ...(path === "/api/health"
      ? { healthD1Ms: samples.map((sample) => sample.healthD1Ms) } : {}),
    ...(new URL(path, base).pathname === "/api/dashboard/discount-history"
      ? { navHistoryTiming: samples.map((sample) => sample.navHistoryTiming) } : {}),
    ...(samples.some((sample) => sample.originTiming != null)
      ? { originTiming: samples.map((sample) => sample.originTiming) } : {}),
    ...(path === "/api/fx/dashboard"
      ? { fxTiming: samples.map((sample) => sample.fxTiming) } : {}),
    rateLimitedAttempts,
    timeoutRetries,
  };
}

async function stopChrome(chrome) {
  if (chrome.exitCode !== null || chrome.signalCode !== null) return;
  chrome.kill("SIGTERM");
  const deadline = Date.now() + 3000;
  while (chrome.exitCode === null && chrome.signalCode === null && Date.now() < deadline) {
    await sleep(50);
  }
  if (chrome.exitCode === null && chrome.signalCode === null) chrome.kill("SIGKILL");
}

async function devtoolsPort(profileDir, chrome, lastError, spawnError = () => null) {
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    if (spawnError()) throw spawnError();
    if (chrome.exitCode !== null || chrome.signalCode !== null) {
      throw new Error("Chrome stopped before DevTools: " + lastError());
    }
    try {
      const port = Number(readFileSync(join(profileDir, "DevToolsActivePort"), "utf8").split(/\r?\n/)[0]);
      if (Number.isInteger(port) && port > 0) {
        const response = await fetch("http://127.0.0.1:" + port + "/json/version", {
          signal: AbortSignal.timeout(1000),
        });
        if (response.ok) return port;
      }
    } catch {
      // The ephemeral debugging socket may not be ready yet.
    }
    await sleep(150);
  }
  throw new Error("Chrome DevTools timeout: " + lastError());
}

class CdpSession {
  constructor(socketUrl) {
    this.ws = new WebSocket(socketUrl);
    this.serial = 0;
    this.pending = new Map();
    this.handlers = new Map();
  }
  on(method, listener) {
    const listeners = this.handlers.get(method) || [];
    listeners.push(listener);
    this.handlers.set(method, listeners);
  }
  async connect() {
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("CDP socket timeout")), 10000);
      this.ws.addEventListener("open", () => { clearTimeout(timer); resolve(); }, { once: true });
      this.ws.addEventListener("error", () => { clearTimeout(timer); reject(new Error("CDP connection failed")); }, { once: true });
    });
    this.ws.addEventListener("message", (event) => {
      const message = JSON.parse(event.data);
      if (message.method) {
        for (const listener of this.handlers.get(message.method) || []) {
          listener(message.params || {});
        }
        return;
      }
      if (!message.id) return;
      const request = this.pending.get(message.id);
      if (!request) return;
      this.pending.delete(message.id);
      if (message.error) request.reject(new Error(JSON.stringify(message.error)));
      else request.resolve(message.result || {});
    });
  }
  send(method, params = {}) {
    const id = ++this.serial;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async evaluate(expression) {
    const response = await this.send("Runtime.evaluate", {
      expression, awaitPromise: true, returnByValue: true,
    });
    if (response.exceptionDetails) throw new Error(JSON.stringify(response.exceptionDetails));
    return response.result?.value;
  }
  close() {
    this.ws.close();
  }
}

/**
 * Installed only by CDP in synthetic Chrome, before React loads. A MutationObserver
 * records the FIRST animation frame after a route's real data marker is ready.
 * That removes the ~120ms CDP poll/scheduling artifact from SPA measurements.
 */
function syntheticObserver(routeDefinitions, screenState) {
  const readyAt = Object.create(null);
  const longTasks = [];
  let pendingFrame = false;
  const monitor = {
    readyAt, longTasks,
    arm(hash) {
      delete readyAt[hash];
      schedule();
    },
  };
  Object.defineProperty(window, "__otelloSynthetic", { value: monitor });

  function check() {
    pendingFrame = false;
    const state = screenState(routeDefinitions);
    if (state?.ready && state.label) {
      const hash = location.hash.toLowerCase();
      if (readyAt[hash] == null) readyAt[hash] = performance.now();
    }
  }
  function schedule() {
    if (pendingFrame) return;
    pendingFrame = true;
    requestAnimationFrame(check);
  }

  new MutationObserver(schedule).observe(document, {
    childList: true, characterData: true, subtree: true,
  });
  window.addEventListener("hashchange", schedule);
  document.addEventListener("DOMContentLoaded", schedule);
  try {
    new PerformanceObserver((list) => {
      for (const item of list.getEntries()) {
        if (longTasks.length < 200) {
          longTasks.push({ start: item.startTime, duration: item.duration });
        }
      }
    }).observe({ type: "longtask", buffered: true });
  } catch {
    // Long Tasks API may not be supported in some Chrome versions.
  }
  schedule();
}

function observerInjection() {
  return "(" + syntheticObserver.toString() + ")(" +
    JSON.stringify(ROUTES) + ", (" + screenState.toString() + "))";
}

function routeStatusScript() {
  return "(() => { const routeDefinitions = " + JSON.stringify(ROUTES) +
    "; return (" + screenState.toString() + ")(routeDefinitions); })()";
}

async function waitForRoute(session, route, timeoutMs = 25000) {
  const deadline = Date.now() + timeoutMs;
  let state;
  while (Date.now() < deadline) {
    state = await session.evaluate(routeStatusScript());
    if (state?.error) throw new Error("Investor data error on " + route.hash);
    if (state?.unavailable && !state?.ready) {
      throw new Error("Investor data unavailable on " + route.hash);
    }
    if (state?.ready && state.label === route.label) return;
    await sleep(120);
  }
  throw new Error("No valid main content within " + timeoutMs + "ms on " + route.hash +
    "; last state: " + JSON.stringify(state));
}

function metricsScript(transitionStart = false) {
  return "(async () => { await new Promise(resolve => requestAnimationFrame(resolve)); " +
    "const routeDefinitions = " + JSON.stringify(ROUTES) + "; " +
    "const screenState = (" + screenState.toString() + "); " +
    "return (" + extractBrowserMetrics.toString() + ")(" +
    (transitionStart ? "window.__otelloPerfNavigationStart" : "0") +
    "); })()";
}

function extractBrowserMetrics(transitionStartMs = 0) {
  const status = screenState(routeDefinitions);
  const now = performance.now();
  const markerAt = window.__otelloSynthetic?.readyAt?.[location.hash.toLowerCase()];
  // Keep the first-ready timestamp; never measure a second CDP poll as "load time".
  const firstReadyAt = Number.isFinite(markerAt) && markerAt >= transitionStartMs
    ? markerAt : now;
  const nav = performance.getEntriesByType("navigation")[0];
  const resources = performance.getEntriesByType("resource")
    .filter((entry) => entry.startTime >= transitionStartMs && entry.startTime <= firstReadyAt)
    .map((entry) => {
      try {
        const url = new URL(entry.name);
        if (url.origin !== location.origin) return null;
        return {
          path: url.pathname,
          durationMs: Math.round(entry.duration),
          // Same-origin browser timings include connection setup and queueing.
          // Do not report cached Server-Timing values as current Worker CPU.
          firstByteMs: entry.responseStart > 0
            ? Math.round(entry.responseStart - entry.startTime) : null,
          downloadMs: entry.responseStart > 0
            ? Math.round(entry.responseEnd - entry.responseStart) : null,
          responseEndMs: Math.round(entry.responseEnd),
          transferBytes: entry.transferSize || 0,
          decodedBytes: entry.decodedBodySize || 0,
          initiator: entry.initiatorType,
        };
      } catch {
        return null;
      }
    })
    .filter(Boolean);
  const apiResources = resources
    .filter((entry) => entry.path.startsWith("/api/"))
    .sort((a, b) => b.durationMs - a.durationMs)
    .slice(0, 5);
  const scriptResources = resources
    .filter((entry) => entry.initiator === "script" ||
      /\.(?:m?js)$/.test(entry.path))
    .sort((a, b) => b.durationMs - a.durationMs)
    .slice(0, 5);
  const longTasks = (window.__otelloSynthetic?.longTasks || [])
    .filter((task) => task.start < firstReadyAt &&
      task.start + task.duration > transitionStartMs)
    .map((task) => Math.min(firstReadyAt, task.start + task.duration) -
      Math.max(transitionStartMs, task.start));
  const domReadyAt = nav?.domContentLoadedEventEnd ?? null;
  return {
    firstDataMs: Math.round(firstReadyAt - transitionStartMs),
    documentTtfbMs: !transitionStartMs && nav ? Math.round(nav.responseStart) : null,
    domReadyMs: !transitionStartMs && domReadyAt != null ? Math.round(domReadyAt) : null,
    domToDataMs: !transitionStartMs && domReadyAt != null
      ? Math.round(Math.max(0, firstReadyAt - domReadyAt)) : null,
    apiResources,
    scriptResources,
    longTaskCount: longTasks.length,
    longTaskMaxMs: Math.round(Math.max(0, ...longTasks)),
    longTaskTotalMs: Math.round(longTasks.reduce((sum, value) => sum + value, 0)),
    observerCaptured: Number.isFinite(markerAt) && markerAt >= transitionStartMs,
    // Read lag does not count towards first-content time when observer captured it.
    observerReadLagMs: Math.round(Math.max(0, now - firstReadyAt)),
    status,
  };
}

async function probeBrowserAttempt(hash, { profileCpu = false } = {}) {
  let profileDir = null;
  let chrome = null;
  let session = null;
  let stage = "profile_create";
  let stderr = "";
  let spawnError = null;
  const apiTrace = createApiDiagnostics(base.origin);
  return withBrowserCleanup(async () => {
    try {
      profileDir = mkdtempSync(join(tmpdir(), "otello-prod-perf-"));
      stage = "chrome_spawn";
      chrome = spawn(chromeBin, [
      "--headless=new", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
      "--disable-background-networking", "--disable-extensions", "--no-first-run",
      "--window-size=1440,1100", "--remote-debugging-address=127.0.0.1",
      "--remote-debugging-port=0", "--user-data-dir=" + profileDir, "about:blank",
    ], { stdio: ["ignore", "ignore", "pipe"] });
      chrome.on("error", (error) => { spawnError = error; });
      chrome.stderr.on("data", (data) => { stderr = (stderr + String(data)).slice(-2000); });
      stage = "chrome_start";
      const port = await devtoolsPort(profileDir, chrome, () => stderr, () => spawnError);
      stage = "tab_create";
      const response = await fetch("http://127.0.0.1:" + port + "/json/new?about:blank", {
        method: "PUT", signal: AbortSignal.timeout(5000),
      });
      if (!response.ok) throw new Error("Unable to create Chrome tab");
      const tab = await response.json();
      stage = "cdp_connect";
      session = new CdpSession(tab.webSocketDebuggerUrl);
      await session.connect();
      stage = "cdp_setup";
      for (const method of [
        "Network.requestWillBeSent", "Network.responseReceived",
        "Network.loadingFailed", "Network.loadingFinished",
      ]) session.on(method, (params) => apiTrace.onEvent(method, params));
      await session.send("Network.enable");
      await session.send("Runtime.enable");
      await session.send("Page.enable");
      await session.send("Page.addScriptToEvaluateOnNewDocument", {
        source: observerInjection(),
      });
      const pageUrl = new URL("/" + hash, base).toString();
      if (profileCpu) {
        await session.send("Profiler.enable");
        await session.send("Profiler.setSamplingInterval", { interval: 1000 });
        await session.send("Profiler.start");
      }
      stage = "navigate";
      const navigation = await session.send("Page.navigate", { url: pageUrl });
      if (navigation.errorText) throw new Error("CDP navigation failed");
      const route = ROUTES.find((item) => item.hash === hash);
      if (!route) throw new Error("Unknown synthetic route: " + hash);
      stage = "wait_for_content";
      await waitForRoute(session, route);
      stage = "read_metrics";
      const metrics = await session.evaluate(metricsScript());
      if (!metrics?.status?.ready || metrics.status.label !== route.label) {
        throw new Error("First-screen data lost on " + hash);
      }
      stage = "cpu_profile";
      const cpuProfile = profileCpu
        ? summarizeCpuProfile((await session.send("Profiler.stop")).profile, base.origin)
        : null;
      return { route: hash, ...metrics, ...(cpuProfile ? { cpuProfile } : {}) };
    } catch (error) {
      let pageState = null;
      if (session) {
        try { pageState = await session.evaluate(routeStatusScript()); } catch { /* Chrome may be gone. */ }
      }
      const failure = new Error("Synthetic cold load failed on " + hash);
      failure.diagnosis = classifyColdFailure(spawnError || error, pageState, apiTrace.snapshot(), spawnError ? "chrome_spawn" : stage);
      throw failure;
    }
  }, [
    ["cdp_close", () => session?.close()],
    ["chrome_stop", () => chrome && !spawnError ? stopChrome(chrome) : undefined],
    ["profile_remove", () => removeBrowserProfile(profileDir)],
  ]);
}

/** A failed cold load is retried once in a completely new Chrome profile. */
async function probeBrowser(hash) {
  const result = await probeColdWithRetry(
    () => probeBrowserAttempt(hash),
    (failedAttempt) => sleep(failedAttempt?.diagnosis?.category === "rate_limited" ? 8000 : 900),
  );
  if (result.ok) return { ...result.metrics, attempts: result.attempts };
  const error = new Error("Two unsuccessful cold loads on " + hash + ": " +
    result.attempts.map((a) => a.diagnosis.category).join(" / "));
  error.attempts = result.attempts;
  throw error;
}

/** Same browser + cache, measuring user-menu navigation without page reload. */
async function probeSpaNavigationAttempt() {
  let profileDir = null;
  let chrome = null;
  let session = null;
  let stage = "profile_create";
  let stderr = "";
  let spawnError = null;
  const apiTrace = createApiDiagnostics(base.origin);
  return withBrowserCleanup(async () => {
    try {
      profileDir = mkdtempSync(join(tmpdir(), "otello-prod-spa-perf-"));
      stage = "chrome_spawn";
      chrome = spawn(chromeBin, [
      "--headless=new", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
      "--disable-background-networking", "--disable-extensions", "--no-first-run",
      "--window-size=1440,1100", "--remote-debugging-address=127.0.0.1",
      "--remote-debugging-port=0", "--user-data-dir=" + profileDir, "about:blank",
    ], { stdio: ["ignore", "ignore", "pipe"] });
      chrome.on("error", (error) => { spawnError = error; });
      chrome.stderr.on("data", (data) => { stderr = (stderr + String(data)).slice(-2000); });
      stage = "chrome_start";
      const port = await devtoolsPort(profileDir, chrome, () => stderr, () => spawnError);
      stage = "tab_create";
      const response = await fetch("http://127.0.0.1:" + port + "/json/new?about:blank", {
        method: "PUT", signal: AbortSignal.timeout(5000),
      });
      if (!response.ok) throw new Error("Unable to create Chrome tab for SPA");
      const tab = await response.json();
      stage = "cdp_connect";
      session = new CdpSession(tab.webSocketDebuggerUrl);
      await session.connect();
      stage = "cdp_setup";
      for (const method of [
        "Network.requestWillBeSent", "Network.responseReceived",
        "Network.loadingFailed", "Network.loadingFinished",
      ]) session.on(method, (params) => apiTrace.onEvent(method, params));
      await session.send("Network.enable");
      await session.send("Runtime.enable");
      await session.send("Page.enable");
      await session.send("Page.addScriptToEvaluateOnNewDocument", {
        source: observerInjection(),
      });
      stage = "navigate";
      const navigation = await session.send("Page.navigate", { url: new URL("/#oversikt", base).toString() });
      if (navigation.errorText) throw new Error("CDP navigation failed");
      stage = "wait_for_content";
      await waitForRoute(session, ROUTES[0]);
      const result = [];
  
      for (const route of [...ROUTES.slice(1), ROUTES[0]]) {
        stage = "navigate";
        const clicked = await session.evaluate(`(() => {
          const button = [...document.querySelectorAll("button")].find(
            (item) => item.textContent?.trim() === ${JSON.stringify(route.label)}
          );
          if (!button || button.disabled) return false;
          window.__otelloPerfNavigationStart = performance.now();
          window.__otelloSynthetic?.arm(${JSON.stringify(route.hash)}, window.__otelloPerfNavigationStart);
          button.click();
          return true;
        })()`);
        if (!clicked) throw new Error("Navigation button missing: " + route.label);
        stage = "wait_for_content";
        await waitForRoute(session, route);
        stage = "read_metrics";
        const metrics = await session.evaluate(metricsScript(true));
        if (!metrics?.status?.ready || metrics.status.label !== route.label) {
          throw new Error("SPA content lost on " + route.hash);
        }
        result.push({
          label: route.label,
          route: route.hash,
          navigationMs: metrics.firstDataMs,
          apiResources: metrics.apiResources,
          scriptResources: metrics.scriptResources,
          longTaskCount: metrics.longTaskCount,
          longTaskTotalMs: metrics.longTaskTotalMs,
          observerCaptured: metrics.observerCaptured,
          observerReadLagMs: metrics.observerReadLagMs,
        });
      }
      return result;
    } catch (error) {
      const failure = new Error("Synthetic SPA navigation failed");
      failure.diagnosis = classifyColdFailure(spawnError || error, null, apiTrace.snapshot(), spawnError ? "chrome_spawn" : stage);
      throw failure;
    }
  }, [
    ["cdp_close", () => session?.close()],
    ["chrome_stop", () => chrome && !spawnError ? stopChrome(chrome) : undefined],
    ["profile_remove", () => removeBrowserProfile(profileDir)],
  ]);
}

function isRateLimitedDiagnosis(diagnosis) {
  return diagnosis?.category === "rate_limited" ||
    Boolean(diagnosis?.apiIssues?.some((item) => item.status === 429));
}

async function probeSpaNavigation() {
  try {
    return { navigation: await probeSpaNavigationAttempt(), recoveredRateLimit: false };
  } catch (initialError) {
    const firstLimited = isRateLimitedDiagnosis(initialError?.diagnosis);
    console.log("SPA navigation retry after transient failure: " +
      (firstLimited ? "rate_limited" : String(initialError).slice(0, 250)));
    await sleep(firstLimited ? 8000 : 1000);
    try {
      return {
        navigation: await probeSpaNavigationAttempt(),
        recoveredRateLimit: firstLimited,
      };
    } catch (retryError) {
      if (isRateLimitedDiagnosis(retryError?.diagnosis)) {
        const limited = new Error("SPA navigation HTTP 429");
        limited.status = 429;
        throw limited;
      }
      throw retryError;
    }
  }
}

async function main() {
  const result = {
    checkedAt: new Date().toISOString(),
    site: base.origin,
    probeRegion,
    browser: [],
    navigation: [],
    api: [],
    recoveredColdLoads: [],
    coldFailures: [],
    recoveredApiTimeouts: [],
    persistentApiTimeouts: [],
    rateLimits: [],
    errors: [],
    overviewCpuProfile: null,
  };
  for (const endpoint of [
    "/api/health", "/api/dashboard/bootstrap", "/api/dashboard/summary",
    "/api/dashboard/economic", "/api/buybacks/overview-status", "/api/overview/events",
    "/api/dashboard/discount-history?days=365&max_points=72",
    "/api/market/quotes", "/api/buybacks/dashboard", "/api/bemobi/dashboard",
    "/api/bemobi/consensus", "/api/fx/dashboard", "/api/brazil/dashboard",
    "/api/news-events", "/api/dashboard/runtime-status",
  ]) {
    try {
      const measured = await probeApi(endpoint);
      result.api.push(measured);
      if (measured.timeoutRetries) {
        result.recoveredApiTimeouts.push({
          path: new URL(endpoint, base).pathname, retries: measured.timeoutRetries,
        });
      }
      if (measured.rateLimitedAttempts) {
        result.rateLimits.push({
          scope: "api", path: new URL(endpoint, base).pathname,
          attempts: measured.rateLimitedAttempts, recovered: true,
        });
      }
    } catch (error) {
      if (isRateLimitError(error)) {
        result.rateLimits.push({
          scope: "api", path: new URL(endpoint, base).pathname,
          attempts: error.rateLimitedAttempts, recovered: false,
        });
      } else {
        if (isTimeoutError(error)) {
          result.persistentApiTimeouts.push({
            path: new URL(endpoint, base).pathname, attempts: error.timeoutAttempts || 1,
          });
        }
        result.errors.push(endpoint + ": " + String(error));
      }
    }
  }
  for (const { hash } of ROUTES) {
    // Browser requests share the same production IP rate limit as API probes.
    await sleep(1500);
    try {
      const measured = await probeBrowser(hash);
      result.browser.push(measured);
      if (measured.attempts.length > 1) {
        result.recoveredColdLoads.push({ route: hash, attempts: measured.attempts });
      }
      if (measured.attempts.some((a) => isRateLimitedDiagnosis(a.diagnosis))) {
        result.rateLimits.push({ scope: "cold_load", route: hash, recovered: true });
      }
    } catch (error) {
      const attempts = error.attempts || [];
      result.coldFailures.push({ route: hash, attempts });
      if (attempts.length && attempts.every((a) => isRateLimitedDiagnosis(a.diagnosis))) {
        result.rateLimits.push({ scope: "cold_load", route: hash, recovered: false });
      } else {
        result.errors.push(hash + ": " + String(error));
      }
    }
  }
  // Let the 12 cold loads settle before a separate browser clicks through
  // all routes. Keep the pause outside both the API probes and click timings.
  await sleep(12_000);
  try {
    const spa = await probeSpaNavigation();
    result.navigation = spa.navigation;
    if (spa.recoveredRateLimit) {
      result.rateLimits.push({ scope: "navigation", recovered: true });
    }
  } catch (error) {
    if (isRateLimitError(error)) {
      result.rateLimits.push({ scope: "navigation", recovered: false });
    } else {
      result.errors.push("SPA navigation: " + String(error));
    }
  }
  // Optional independent Chrome run: sampling must never contaminate baseline metrics.
  const overview = result.browser.find((item) => item.route === "#oversikt");
  if (overview?.longTaskTotalMs >= 250 && !result.errors.length && !result.rateLimits.length) {
    await sleep(5000); // Reduce pressure on production rate limits.
    try {
      const profiled = await probeBrowserAttempt("#oversikt", { profileCpu: true });
      result.overviewCpuProfile = {
        status: "ok",
        profiledLoadMs: profiled.firstDataMs,
        ...profiled.cpuProfile,
      };
    } catch (error) {
      result.overviewCpuProfile = {
        status: "unavailable",
        category: error?.diagnosis?.category || "profile_error",
      };
    }
  }
  // Keep separate reliability measures: successful retries must not erase transient failures.
  const apiSpikes = result.api.filter((item) => item.maxTotalMs >= 1500);
  const slowApiSamples = result.api.reduce((total, item) =>
    total + item.sampleTotalMs.filter((value) => value >= 1500).length, 0);
  const slowColdLoads = result.browser.filter((item) => item.firstDataMs >= 3000);
  const traceCandidates = slowTraceCandidates(result.api);
  result.reliability = {
    coldFirstPass: result.browser.length - result.recoveredColdLoads.length,
    coldTotal: ROUTES.length,
    recoveredColdLoads: result.recoveredColdLoads.length,
    recoveredApiTimeouts: result.recoveredApiTimeouts.reduce((total, item) => total + item.retries, 0),
    apiSpikeCount: slowApiSamples,
    apiSpikeEndpointCount: apiSpikes.length,
    slowColdLoadCount: slowColdLoads.length,
  };
  writeFileSync(reportPath, JSON.stringify(result, null, 2) + "\n");

  function resourceLabel(resource) {
    if (!resource) return "–";
    // Render only same-origin path, no query strings or third-party origins.
    return "`" + resource.path.replace(/\|/g, "") + "` " + resource.durationMs + " ms" +
      (resource.firstByteMs == null ? "" :
        " (første byte " + resource.firstByteMs + " ms, nedlasting " + resource.downloadMs + " ms)");
  }
  const outliers = result.browser
    .filter((b) => (b.domToDataMs ?? 0) > 1000)
    .sort((a, b) => b.domToDataMs - a.domToDataMs)
    .slice(0, 5);
  function attemptSummary(attempts) {
    return attempts.map((attempt) => {
      if (attempt.outcome === "success") return "forsøk " + attempt.attempt + ": OK (" + attempt.firstDataMs + " ms)";
      const diagnosis = attempt.diagnosis;
      const api = diagnosis.apiIssues.map((issue) =>
        issue.path + " " + (issue.status ?? issue.category));
      const pending = diagnosis.pendingApiPaths.map((path) => path + " (venter)");
      return "forsøk " + attempt.attempt + ": " + diagnosis.category +
        (diagnosis.browserProbe ? " [" + diagnosis.browserProbe.stage + "/" + diagnosis.browserProbe.reason + "]" : "") +
        (diagnosis.cleanup?.length ? " [opprydding: " + diagnosis.cleanup.map((item) => item.stage + "/" + item.reason).join(", ") + "]" : "") +
        (api.length || pending.length ? " [" + [...api, ...pending].join(", ") + "]" : "") +
        " (markør=" + diagnosis.page.markerFound + ", laster=" + diagnosis.page.loading +
        ", utilgjengelig=" + diagnosis.page.unavailable + ")";
    }).join("; ");
  }
  const brazil = result.api.find((item) => item.endpoint === "/api/brazil/dashboard");
  const health = result.api.find((item) => item.endpoint === "/api/health");
  const fx = result.api.find((item) => item.endpoint === "/api/fx/dashboard");
  const navHistory = result.api.find((item) =>
    new URL(item.endpoint, base).pathname === "/api/dashboard/discount-history");
  const lines = [
    "## OtelloTracker – produksjonsytelse",
    "",
    "Målt " + result.checkedAt + " fra " + probeRegion + " med fersk Chrome-profil per direkte åpning.",
    "",
    "### Første synlige hoveddata",
    "",
    "| Side | Hoveddata | DOM klar | DOM → data | Tregeste JS | Tregeste API | Lange oppgaver |",
    "| --- | ---: | ---: | ---: | --- | --- | ---: |",
    ...result.browser.map((b) =>
      "| " + (ROUTES.find((route) => route.hash === b.route)?.label || b.route) +
      " | " + b.firstDataMs + " ms | " + (b.domReadyMs ?? "–") + " ms | " +
      (b.domToDataMs == null ? "–" : b.domToDataMs + " ms") +
      " | " + resourceLabel(b.scriptResources?.[0]) +
      " | " + resourceLabel(b.apiResources?.[0]) +
      " | " + (b.longTaskTotalMs ?? "–") + " ms" +
      (b.longTaskCount ? " (" + b.longTaskCount + " oppgaver; maks " + b.longTaskMaxMs + " ms)" : "") + " |"
    ),
    "",
    "### Intern navigering (samme nettleserøkt)",
    "",
    "| Side | Hoveddata | Tregeste JS | Tregeste API | Lange oppgaver |",
    "| --- | ---: | --- | --- | ---: |",
    ...result.navigation.map((n) =>
      "| " + n.label + " | " + n.navigationMs + " ms | " +
      resourceLabel(n.scriptResources?.[0]) + " | " +
      resourceLabel(n.apiResources?.[0]) + " | " +
      (n.longTaskTotalMs ?? "–") + " ms |"
    ),
    "",
    "Observatøravlesning etter første synlige hovedinnhold per sideskift: " +
      result.navigation.map((item) => item.label + " " +
        (item.observerReadLagMs ?? "–") + " ms").join("; ") + ".",
    "Forsinkelsen ved avlesning må ikke legges til den målte tiden for første visning.",
    "",
    "### API – cachetreff og ikke-cachetreff måles separat",
    "",
    "| Endepunkt | Første ikke-HIT | Ikke-HIT median | HIT median | Blandet median | CF-cache (3) |",
    "| --- | ---: | ---: | ---: | ---: | --- |",
    ...result.api.map((a) =>
      "| `" + a.endpoint + "` | " +
      (a.firstUncachedMs == null ? "–" : a.firstUncachedMs + " ms") + " | " +
      (a.uncachedMedianMs == null ? "–" : a.uncachedMedianMs + " ms") + " | " +
      (a.hitMedianMs == null ? "–" : a.hitMedianMs + " ms") + " | " +
      a.medianTotalMs + " ms | " + (a.cfCacheStatus?.join(" / ") || "–") + " |"
    ),
    "Ikke-HIT krever eksplisitt CF-cache MISS, EXPIRED, BYPASS, DYNAMIC eller REVALIDATED. " +
      "STALE, UPDATING og manglende status regnes ikke automatisk som cachemiss. " +
      "Første ikke-HIT vises bare når **første** vellykkede prøve hadde slik status.",
    "",
    "### API-fordeling, D1-diagnostikk og stabilitet",
    "",
    ...result.api.map((a) => "- `" + new URL(a.endpoint, base).pathname +
      "`: prøver " + a.sampleTotalMs.join(" / ") + " ms; første prøve " +
      a.firstSampleTotalMs + " ms; første uten cachetreff " +
      (a.firstUncachedMs == null ? "–" : a.firstUncachedMs + " ms") + "; cache HIT median " +
      (a.hitMedianMs == null ? "–" : a.hitMedianMs + " ms") +
      "; maks " + a.maxTotalMs + " ms."),
    "",
    ...(health?.healthD1Ms ? [
      "Helsekontroll ekstern median " + health.medianTotalMs +
      " ms, intern D1 SELECT 1: " +
      health.healthD1Ms.map((v) => v == null ? "–" : v + " ms").join(" / ") +
      ". Differansen inkluderer oppstart, annen Worker-behandling og nettverk; er ikke målt Worker-CPU.",
    ] : ["Intern D1-timing for helseendepunktet mangler (mulig eldre deploy)."]),
    "Vellykket ved første forsøk: " + result.reliability.coldFirstPass + " av " +
      result.reliability.coldTotal + " direkte sideåpninger; " +
      result.reliability.recoveredColdLoads + " ble gjenopprettet.",
    "API-enkeltprøver >= 1500 ms: " + slowApiSamples +
      " fordelt på " + apiSpikes.length + " endepunkter; førstegangsinnlasting >= 3000 ms: " +
      slowColdLoads.length + ".",
    ...apiSpikes.map((a) => "- SAKTE API: `" + new URL(a.endpoint, base).pathname +
      "` prøver " + a.sampleTotalMs.join(" / ") + " ms; CF " +
      a.cfCacheStatus.join(" / ") + "."),
    ...slowColdLoads.map((b) => "- SAKTE SIDESTART: " + b.route +
      " " + b.firstDataMs + " ms, avlesning etterslep " +
      (b.observerReadLagMs ?? "–") + " ms."),
    "",
    "### Cloudflare Traces – korrelasjon av langsomme API-forespørsler",
    "",
    "Produksjonen bruker tilfeldig Worker trace-sampling og 5 % loggsampling. Det er ikke sikkert disse forespørslene ble samplet. Ray-ID kan søkes med `cloudflare.ray_id = \"<ray-id>\"` i Cloudflare Observability > Traces (velg riktig tidsrom).",
    "Kun API-sti uten spørringsparametere, UTC, Ray-ID, cachestatus og ekstern responstid vises. GitHub-testen kan gå via et annet Cloudflare-datasenter enn en norsk bruker.",
    ...traceCandidates.map((candidate) =>
      "- `" + candidate.path + "` " + candidate.elapsedMs + " ms" +
      ", CF " + candidate.cache +
      ", UTC " + (candidate.utc || "–") +
      ", Ray-ID `" + (candidate.rayId || "–") + "`" +
      ", datasenter " + (candidate.colo || "–") + "."),
    ...(traceCandidates.length ? [] : ["Ingen enkeltforespørsler over 1 500 ms i denne kjøringen."]),
    "",
    "### Cache-MISS – klienttransport og Cloudflare",
    "",
    "| Endepunkt | Totalt | Før utsending | Sendt → headere | App-handler | Resterende etter utsending | Cloudflare-datasenter |",
    "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ...result.api.map((a) => {
      const transport = a.transport?.[0];
      const handler = a.originTiming?.[0]?.handlerMs ?? a.serverTiming?.[0]?.handlerMs ?? a.fxTiming?.[0]?.handlerMs ?? null;
      const afterSend = transport?.sendToHeadersMs ?? null;
      const residue = Number.isFinite(afterSend) && Number.isFinite(handler)
        ? Math.max(0, Math.round(afterSend - handler)) : null;
      const beforeSend = transport && Number.isFinite(transport.fetchToRequestMs)
        && Number.isFinite(transport.requestToSendMs)
        ? transport.fetchToRequestMs + transport.requestToSendMs : null;
      return "| `" + new URL(a.endpoint, base).pathname + "` | " +
        a.sampleTotalMs[0] + " ms | " +
        (beforeSend == null ? "–" : beforeSend + " ms") + " | " +
        (afterSend == null ? "–" : afterSend + " ms") + " | " +
        (handler == null ? "–" : handler + " ms") + " | " +
        (residue == null ? "–" : residue + " ms") + " | " +
        (a.cfColo?.[0] ?? "–") + " |";
    }),
    "",
    "Før utsending omfatter Node/Undici-kø, eventuell DNS og tilkobling/TLS, men kan ikke skille delene.",
    "Sendt → headere omfatter rundtur til Cloudflare, eventuell Worker-oppstart, ASGI/serialisering, D1 og returtrafikk.",
    "Resterende etter utsending er IKKE dokumentert nettverkstid eller Worker CPU; dette er kun differansen mot målt handler.",
    "Målingene gjelder første API-prøve per endepunkt. Cloudflare-datasenter er utledet fra CF-Ray, ikke antatt.",
    "Undici-målinger er frivillige: hvis runtime ikke eksponerer kanalene, vises – i stedet for beregnede gjetninger.",
    "",
    "### D1-radforbruk – første API-prøve per endepunkt",
    "",
    "| Endepunkt | CF-cache | D1-operasjoner med radmetadata / totalt | Rader lest |",
    "| --- | --- | ---: | ---: |",
    ...result.api.map((a) => {
      const t = a.workerTiming?.[0];
      const cache = a.cfCacheStatus?.[0] ?? "–";
      const fresh = ["MISS", "DYNAMIC", "BYPASS"].includes(cache);
      const coverage = fresh && Number.isInteger(t?.requestD1MetaOperations)
        ? t.requestD1MetaObserved + "/" + t.requestD1MetaOperations : "–";
      const rows = fresh && Number.isInteger(t?.requestD1RowsRead)
        ? String(t.requestD1RowsRead) : "–";
      return "| `" + new URL(a.endpoint, base).pathname + "` | " +
        cache + " | " + coverage + " | " + rows + " |";
    }),
    "",
    "Radtall gjelder målt responsgenerering, ikke kontofakturering. Kun MISS/DYNAMIC/BYPASS vises; cachede headere kan ellers gjenta gamle målinger. Manglende metadata er ukjent, ikke null forbruk.",
    "",
    "### Python Worker – oppstart, asgi-import og FastAPI ved cache MISS",
    "",
    "| Endepunkt | Sendt → headere | Worker fetch | asgi-import | ASGI-adapter inkl. app | FastAPI-middleware | Sum D1-lesetid | D1-lesinger | Før/etter Python fetch* |",
    "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ...result.api.map((a) => {
      const net = a.transport?.[0]?.sendToHeadersMs;
      const t = a.workerTiming?.[0];
      const measuredFetch = t?.fetchMs;
      const externalRemainder = Number.isFinite(net) && Number.isFinite(measuredFetch)
        ? Math.max(0, Math.round(net - measuredFetch)) : null;
      const ms = (value) => Number.isFinite(value) ? value + " ms" : "–";
      return "| `" + new URL(a.endpoint, base).pathname + "` | " +
        ms(net) + " | " + ms(measuredFetch) + " | " +
        ms(t?.asgiImportMs) + " | " + ms(t?.asgiMs) + " | " +
        ms(t?.fastapiMs) + " | " + ms(t?.requestD1TotalMs) + " | " +
        (t?.requestD1Reads ?? "–") + " | " + ms(externalRemainder) + " |";
    }),
    "",
    "*Resterende tid er tiden utenfor den målte Python fetch-funksjonen. Den inkluderer transport, Cloudflare og mulig initialisering av Python-runtime, men kan IKKE alene tolkes som cold start.",
    "Worker fetch måles fra første instruksjon i Python Default.fetch til ASGI har returnert en Response. Start av isolatet/Pyodide før dette punktet er utenfor målingen.",
    "ASGI-adapter inkluderer FastAPI, og FastAPI-middleware omfatter også ventetid i endepunkter. Disse tallene kan ikke summeres som uavhengige faser.",
    "D1-målingene gjelder kun Nyheter og Datakvalitet. D1-lesetid summerer databaseoppslag i én forespørsel og kan overstige veggklokketiden ved parallellitet; den er ikke en egen oppstartsfase.",
    "Cloudflare-cache HIT kan videreføre måleheadere fra en tidligere MISS; tabellen viser kun første prøve.",
    "",
    "### Nyheter – sammenligning med samme Cloudflare-datasenter",
    "",
    ...(() => {
      const samples = originPeerComparison(result.api);
      const ms = value => Number.isFinite(value) ? value + " ms" : "–";
      return samples.length ? samples.map(p =>
        "- Prøve " + (p.index + 1) + " (" + p.colo + "): sendt → headere " +
        ms(p.sentMs) + ", Python fetch " + ms(p.fetchMs) +
        ", resttid " + ms(p.remainderMs) + "; øvrige endepunkter: median resttid " +
        ms(p.peerRemainderMedianMs) + " (" + p.peerCount + " endepunkter); " +
        "samme endepunkt ved HIT: median sendt → headere " +
        ms(p.hitSendToHeadersMedianMs) + " (" + p.hitCount + " prøver)."
      ) : ["Ingen sammenlignbar origin-prøve med komplett timing og datasenter."];
    })(),
    "",
    "Kun eksplisitte MISS/DYNAMIC/BYPASS med gyldig Python-timing brukes som origin-bevis. HIT er kun ekstern referanse, ikke et nytt origin-mål. Samme datasenter betyr ikke nødvendigvis samme isolat; differansene beviser ikke cold start. Ingen ekstra forespørsler eller endring i trendterskler.",
    "",
    "### Nyheter – fasefordeling ved cache MISS",
    "",
    ...result.api.filter(a => new URL(a.endpoint, base).pathname === "/api/news-events")
      .flatMap(a => (a.workerTiming || []).flatMap((timing, index) => {
        const cache = a.cfCacheStatus?.[index];
        if (!["MISS", "DYNAMIC", "BYPASS", "EXPIRED", "REVALIDATED"].includes(cache)) return [];
        const phases = timing?.newsPhases;
        if (!phases) return ["- Prøve " + (index + 1) + ": nyhetsfasetiming ikke tilgjengelig."];
        const labels = { runtime: "runtime_state", programs: "tilbakekjøpsprogram", actions: "utbytte/JCP",
          quarter: "rapportdato", agenda: "agenda", freshness: "kildeferskhet", ir: "IR",
          pages: "nyhetssider (sum)", merge: "sammenstilling", handler: "handler" };
        return ["- Prøve " + (index + 1) + " (" + cache + "): " +
          Object.entries(labels).filter(([key]) => Number.isFinite(phases[key]))
            .map(([key, label]) => label + " " + phases[key] + " ms").join("; ") + "."];
      })),
    "",
    "Fasene kan overlappe (agenda, IR og kildeferskhet deler runtime-oppslag). Nyhetssider er summen av sekvensielle sideoppslag; handler er veggklokketid. Ingen cachetreff brukes som ny origin-måling.",
    "",
    "### Valuta – interne faser og D1 ved cache MISS",
    "",
    ...(fx?.fxTiming?.map((timing, index) => {
      const cache = fx.cfCacheStatus[index];
      if (!timing) return "- Prøve " + (index + 1) + ": ingen FX Server-Timing (eldre deploy eller cache).";
      const ms = (value) => Number.isFinite(value) ? value + " ms" : "–";
      return "- Prøve " + (index + 1) + " (CF " + cache +
        ", ekstern " + fx.sampleTotalMs[index] + " ms): handler " +
        ms(timing.handlerMs) + "; siste dato " + ms(timing.lookupMs) +
        "; BRL-historikk " + ms(timing.brlSeriesMs) +
        "; USD-historikk " + ms(timing.usdSeriesMs) +
        "; markedskurs " + ms(timing.spotMs) +
        "; beregning " + ms(timing.computeMs) +
        "; summerte D1-lesinger " + ms(timing.d1TotalMs) +
        "; antall D1-oppslag " + (timing.d1Reads ?? "–") +
        (cache === "HIT" ? " [timing fra forrige cachefylling]" : "") + ".";
    }) || ["Ingen FX-prøver registrert."]),
    "BRL, USD og markedskurs hentes parallelt. Fasene overlapper og skal ikke summeres.",
    "D1-tiden er summen av databaseoppslag, ikke eksklusiv veggklokketid.",
    "",
    "### Historisk NAV-rabatt – forhåndsberegning og D1",
    "",
    ...(navHistory?.navHistoryTiming?.map((timing, index) => {
      const cache = navHistory.cfCacheStatus[index];
      if (!timing) {
        return "- Prøve " + (index + 1) + ": ingen NAV-historikk Server-Timing (eldre deploy eller cache).";
      }
      const ms = (value) => Number.isFinite(value) ? value + " ms" : "–";
      return "- Prøve " + (index + 1) + " (Cloudflare " + cache +
        ", ekstern " + navHistory.sampleTotalMs[index] + " ms): forhåndsberegnet " +
        (timing.cache ?? "ukjent") + "; årsak " + (timing.reason ?? "ukjent") +
        "; cacheoppslag " + ms(timing.lookupMs) +
        "; reserveberegning " + ms(timing.fallbackMs) +
        "; samlet D1-lesetid " + ms(timing.d1TotalMs) +
        "; D1-lesinger " + (timing.d1Reads ?? "–") +
        (cache === "HIT" ? " [origin-timing fra tidligere cachefylling]" : "") + ".";
    }) || ["Ingen NAV-historikk API-prøver registrert."]),
    "Forhåndsberegnet HIT/FALLBACK er intern D1-cache, ikke Cloudflare-cache. Manglende timing betyr ikke nødvendigvis reserveberegning.",
    "D1-lesetid summerer spørringer (og kan overstige veggklokketid ved parallellitet). Ingen NAV-verdier eller SQL-parametere logges.",
    "",
    "### Bemobi og tilbakekjøp – Worker-timing ved cache MISS",
    "",
    ...result.api.filter((a) => Array.isArray(a.originTiming)).flatMap((a) =>
      a.originTiming.map((timing, index) => {
        const cache = a.cfCacheStatus[index];
        const timingLabel = !timing
          ? "ingen Server-Timing (før utrulling eller fjernet av cache)"
          : "snapshot " + (timing.snapshot ?? "unknown") + "; handler " +
            (timing.handlerMs ?? "–") + " ms; Python-import " +
            (timing.importMs ?? "–") + " ms; sum D1-lesetid " +
            (timing.d1TotalMs ?? "–") + " ms; D1-lesinger " + (timing.d1Reads ?? "–");
        return "- `" + new URL(a.endpoint, base).pathname + "` prøve " + (index + 1) +
          " (" + cache + ", ekstern " + a.sampleTotalMs[index] + " ms): " + timingLabel +
          (cache === "HIT" ? " [timingen kan gjelde den tidligere cachefyllingen]" : "") + ".";
      })
    ),
    "Sum D1-lesetid kan overstige handlerens veggklokketid ved parallelle spørringer.",
    "Handler-tid omfatter ikke Worker-oppstart, CDN og nettverk før Python-ruten starter.",
    "",
    "### API-timeouts – nye forsøk",
    "",
    ...result.recoveredApiTimeouts.map((item) =>
      "- GJENOPPRETTET: `" + item.path + "` etter " + item.retries +
      " ekstra forsøk (bare vellykkede målinger inngår i medianen)."),
    ...result.persistentApiTimeouts.map((item) =>
      "- VEDVARENDE FEIL: `" + item.path + "` etter " + item.attempts +
      " forsøk (kjøringen feiler)."),
    ...(result.recoveredApiTimeouts.length || result.persistentApiTimeouts.length ? [] :
      ["Ingen API-timeouts registrert."]),
    "",
    "### Brasil – origin-/D1-tidsfordeling",
    "",
    ...(brazil?.serverTiming?.map((timing, index) => {
      if (!timing) return "- Forespørsel " + (index + 1) + ": ingen Server-Timing (eldre deploy eller cache).";
      return "- Forespørsel " + (index + 1) + ": handler " +
        (timing.handlerMs ?? "–") + " ms, D1 " + (timing.d1Ms ?? "–") +
        " ms, JSON " + (timing.parseMs ?? "–") + " ms, snapshot " +
        (timing.snapshot || "–") + ".";
    }) || ["Ingen Brasil-resultat fra API-proben."]),
    "Ved Cloudflare-cache HIT kan Server-Timing gjelde det opprinnelige svaret, ikke gjeldende cachelevering.",
    "",
    "### Oversikt – separat CPU-profil",
    "",
    ...(result.overviewCpuProfile?.status === "ok" ? [
      "Uavhengig diagnostikk: " + result.overviewCpuProfile.profiledLoadMs +
        " ms (IKKE brukt i lastetidstrend), " +
        result.overviewCpuProfile.attributedSamples + " av " +
        result.overviewCpuProfile.totalSamples + " CPU-utvalg knyttet til egne JS-filer.",
      ...result.overviewCpuProfile.topFunctions.map((item) =>
        "- `" + item.path + "` – " + item.functionName + ": ca. " +
        item.estimatedCpuMs + " ms fra sampling (" + item.samples + " utvalg)."),
    ] : [result.overviewCpuProfile?.status === "unavailable"
      ? "Separat profil feilet (" + result.overviewCpuProfile.category +
        "); ordinære målinger er upåvirket."
      : "Ikke utløst: Oversikt hadde under 250 ms lange oppgaver eller en ufullstendig kjøring."]),
    "",
    "### Kandidater for nærmere analyse",
    "",
    ...outliers.map((b) =>
      "- **" + (ROUTES.find((route) => route.hash === b.route)?.label || b.route) +
      "**: " + b.domToDataMs + " ms mellom DOM klar og hoveddata; tregeste JS " +
      resourceLabel(b.scriptResources?.[0]) + "; tregeste API " +
      resourceLabel(b.apiResources?.[0]) + "; lange oppgaver " +
      (b.longTaskTotalMs ?? 0) + " ms. Dette er korrelasjoner, ikke bevist årsak."
    ),
    ...(outliers.length ? [] : ["Ingen sider brukte over 1 sekund fra DOM klar til hovedinnhold i denne kjøringen."]),
    "",
    "### Førstegangsinnlasting: nye forsøk og feilkategorier",
    "",
    ...result.recoveredColdLoads.map((item) =>
      "- **GJENOPPRETTET " + item.route + "**: " + attemptSummary(item.attempts) +
      ". Første feil beholdes i JSON-rapporten."),
    ...result.coldFailures.map((item) =>
      "- **VEDVARENDE FEIL " + item.route + "**: " + attemptSummary(item.attempts)),
    ...(result.recoveredColdLoads.length || result.coldFailures.length ? [] :
      ["Ingen feil ved førstegangsinnlasting."]),
    "",
    "### Rate limiting / datakvalitet",
    "",
    ...result.rateLimits.map((item) =>
      "- HTTP 429: " + item.scope + " " + (item.path || item.route || "") +
      " (" + (item.recovered ? "gjenopprettet" : "ikke gjenopprettet") + ")" +
      (item.attempts ? ", " + item.attempts + " avviste forsøk" : "")),
    ...(result.rateLimits.length ? [
      "Rate-limit-påvirkede kjøringer utelates fra trendmedianer; ventetid regnes ikke som API-latenstid.",
    ] : ["Ingen rate limiting registrert."]),
    "",
    "### Diagnose",
    "",
    ...result.errors.map((e) => "- FEIL: " + e),
    ...(result.errors.length ? [] : ["Ingen feil ved de syntetiske kontrollene."]),
    "",
    "Målingene er syntetiske og representerer ikke reelle brukeres nettverk eller en statistisk P95.",
    "Forespørselstider inkluderer nettverk, Cloudflare og eventuell cache, og er ikke ren Worker-CPU-tid.",
    "JS-ressurstider er nettverksvarighet, IKKE JavaScript-eksekvering. Lange oppgaver er bare oppgaver over 50 ms.",
    "DOM → data måler intervallet fra DOMContentLoaded til første animasjonsramme med hovedinnhold; negativ tid avrundes til null.",
    "CF-cache er bare HTTP-header observert av Node; fravær betyr ikke automatisk cachemiss.",
  ];
  const summary = lines.join("\n") + "\n";
  console.log(summary);
  if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, summary);
  for (const item of apiSpikes) {
    console.log("::warning::API-enkeltprøve over 1500 ms for " +
      new URL(item.endpoint, base).pathname + ": " + item.maxTotalMs + " ms.");
  }
  for (const item of result.recoveredApiTimeouts) {
    console.log("::warning::API-timeout gjenopprettet for " + item.path +
      " etter " + item.retries + " ekstra forsøk.");
  }
  for (const item of result.recoveredColdLoads) {
    console.log("::warning::Førsteinnlasting feilet, men nytt Chrome-forsøk lyktes for " +
      item.route + ": " + attemptSummary(item.attempts));
  }
  if (result.rateLimits.length) {
    console.log("::warning::Ytelsesmålingen ble påvirket av HTTP 429; " +
      "rapporten er ufullstendig og ekskluderes fra trendberegningen.");
  }
  if (result.errors.length) {
    process.stderr.write("Performance monitor failed: " + result.errors.join(" | ") + "\n");
    process.exitCode = 1;
  } else {
    for (const item of result.browser) {
      if (item.firstDataMs > 5000) console.log("::warning::Sakte førsteside " + item.route + ": " + item.firstDataMs + " ms");
    }
    for (const item of result.navigation) {
      if (item.navigationMs > 3000) console.log("::warning::Tregt sideskifte " + item.route + ": " + item.navigationMs + " ms");
    }
  }
}

await main();
