import { cachePreloadedJson } from "./navigationDataPreload.ts";

export type BootstrapComponent = "summary" | "economic" | "quotes" | "buyback" | "events";

type BootstrapPayload = {
  summary?: unknown;
  economic?: unknown;
  quotes?: unknown;
  buyback?: unknown;
  events?: unknown;
  meta?: {
    source?: string;
    snapshot_version?: number | null;
    generated_at?: string | null;
    server_ms?: number | null;
  };
};

type DashboardPair = {
  summary: Record<string, unknown>;
  economic: Record<string, unknown>;
};

type StoredBootstrap = {
  cacheVersion: number;
  storedAt: number;
  payload: BootstrapPayload;
};

const COMPONENT_BY_PATH: Record<string, BootstrapComponent> = {
  "/api/dashboard/summary": "summary",
  "/api/dashboard/economic": "economic",
  "/api/market/quotes": "quotes",
  "/api/buybacks/overview-status": "buyback",
  "/api/overview/events": "events"
};

const CLIENT_CACHE_KEY = "otello.dashboard.bootstrap.v3";
const CLIENT_CACHE_VERSION = 3;
const CLIENT_CACHE_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;
const BOOTSTRAP_HEDGE_MS = 750;
// Give secondary cards one extra interval before starting duplicate requests.
// A failed or incomplete bootstrap still starts all necessary fallbacks immediately.
const SECONDARY_HEDGE_MS = 2 * BOOTSTRAP_HEDGE_MS;
const PAIR_TIMEOUT_MS = 5_000;
const NAV_PAIR_PATH = "/api/dashboard/nav-pair";
const STARTUP_BOOTSTRAP_MAX_AGE_MS = 30_000;

let installed = false;
let bootstrapPromise: Promise<BootstrapPayload | null> | null = null;
let pairedStartupStartedAt: number | null = null;
let startupPair: DashboardPair | null = null;
let storedBootstrap: StoredBootstrap | null | undefined;
const servedFromBootstrap = new Set<BootstrapComponent>();
const servedFromClientCache = new Set<BootstrapComponent>();
const revalidationListeners = new Map<BootstrapComponent, Set<(value: unknown) => void>>();
let revalidatedBootstrap: BootstrapPayload | null = null;

function requestUrl(input: RequestInfo | URL): URL | null {
  try {
    if (typeof input === "string") return new URL(input, window.location.origin);
    if (input instanceof URL) return new URL(input.href, window.location.origin);
    return new URL(input.url, window.location.origin);
  } catch {
    return null;
  }
}

function requestMethod(input: RequestInfo | URL, init?: RequestInit): string {
  if (init?.method) return init.method.toUpperCase();
  if (typeof Request !== "undefined" && input instanceof Request) return input.method.toUpperCase();
  return "GET";
}

function isObject(value: unknown): value is Record<string, unknown> {
  return value != null && typeof value === "object" && !Array.isArray(value);
}

function completeBootstrap(payload: BootstrapPayload | null): payload is BootstrapPayload {
  return payload != null
    && isObject(payload.summary)
    && isObject(payload.economic)
    && isObject(payload.quotes)
    && isObject(payload.buyback)
    && isObject(payload.events);
}

function validStoredAge(storedAt: unknown, now = Date.now()): boolean {
  return typeof storedAt === "number" && Number.isFinite(storedAt)
    && storedAt <= now && now - storedAt <= CLIENT_CACHE_MAX_AGE_MS;
}

function loadStoredBootstrap(): StoredBootstrap | null {
  if (typeof window === "undefined") return null;
  if (storedBootstrap !== undefined) {
    if (storedBootstrap !== null && !validStoredAge(storedBootstrap.storedAt)) {
      storedBootstrap = null;
    }
    return storedBootstrap;
  }
  try {
    const raw = window.localStorage.getItem(CLIENT_CACHE_KEY);
    if (!raw) {
      storedBootstrap = null;
      return storedBootstrap;
    }
    const stored = JSON.parse(raw) as Partial<StoredBootstrap>;
    if (stored.cacheVersion !== CLIENT_CACHE_VERSION
      || !validStoredAge(stored.storedAt)
      || !completeBootstrap(stored.payload ?? null)) {
      window.localStorage.removeItem(CLIENT_CACHE_KEY);
      storedBootstrap = null;
      return storedBootstrap;
    }
    storedBootstrap = stored as StoredBootstrap;
    return storedBootstrap;
  } catch {
    storedBootstrap = null;
    return storedBootstrap;
  }
}

function storeBootstrap(payload: BootstrapPayload): void {
  if (typeof window === "undefined" || !completeBootstrap(payload)) return;
  try {
    const stored: StoredBootstrap = {
      cacheVersion: CLIENT_CACHE_VERSION,
      storedAt: Date.now(),
      payload
    };
    window.localStorage.setItem(CLIENT_CACHE_KEY, JSON.stringify(stored));
    storedBootstrap = stored;
  } catch {
    // Storage can be unavailable in private/restricted browser contexts. Network bootstrap remains the fallback.
  }
}

// Keep independent poll results in this tab without changing the age of the persisted snapshot.
const latestPolls = new Map<BootstrapComponent, { storedAt: number; value: unknown }>();

export function rememberDashboardPoll(url: string, value: unknown): void {
  const component = COMPONENT_BY_PATH[url];
  if (component && !servedFromClientCache.has(component) && isObject(value)) {
    latestPolls.set(component, { storedAt: Date.now(), value });
  }
}

export function getCachedDashboardComponent<T>(component: BootstrapComponent): T | null {
  const poll = latestPolls.get(component);
  if (poll && validStoredAge(poll.storedAt)) return poll.value as T;
  const stored = loadStoredBootstrap();
  const value = stored?.payload[component];
  return isObject(value) ? value as T : null;
}

/** Read a last-good first-screen value before React's first render. */
export function getCachedDashboardComponentForUrl<T>(url: string): T | null {
  const parsed = requestUrl(url);
  const component = parsed && parsed.origin === window.location.origin && parsed.search === ""
    ? COMPONENT_BY_PATH[parsed.pathname]
    : undefined;
  const pairAge = pairedStartupStartedAt == null ? Infinity : Date.now() - pairedStartupStartedAt;
  if (pairAge >= 0 && pairAge <= STARTUP_BOOTSTRAP_MAX_AGE_MS
    && (component === "summary" || component === "economic")) {
    // Until the pair arrives, neither half can be seeded from an older generation.
    if (!startupPair) return null;
    return (latestPolls.get(component)?.value ?? startupPair[component]) as T;
  }
  return component == null ? null : getCachedDashboardComponent<T>(component);
}

/**
 * Send the network-validated bootstrap value to mounted first-screen consumers.
 * Without this hand-off, a fast browser-cache paint stayed unchanged until the
 * normal two-minute polling interval, even after revalidation had completed.
 */
export function subscribeDashboardRevalidation<T>(
  url: string,
  listener: (value: T) => void,
): (() => void) | null {
  const parsed = requestUrl(url);
  const component = parsed && parsed.search === "" ? COMPONENT_BY_PATH[parsed.pathname] : undefined;
  if (component == null) return null;

  const listeners = revalidationListeners.get(component) ?? new Set();
  const wrapped = listener as (value: unknown) => void;
  listeners.add(wrapped);
  revalidationListeners.set(component, listeners);

  // Revalidation can finish between the cached first paint and React mounting
  // this listener. Hand over the fresh value here as well, so it is never lost
  // in that short race and left stale until the next polling interval.
  if (servedFromClientCache.has(component) && revalidatedBootstrap != null) {
    const value = revalidatedBootstrap[component];
    if (isObject(value)) listener(value as T);
  }

  return () => {
    listeners.delete(wrapped);
    if (listeners.size === 0) revalidationListeners.delete(component);
  };
}

function publishRevalidatedBootstrap(payload: BootstrapPayload | null): void {
  if (payload == null) return;
  revalidatedBootstrap = payload;
  for (const component of servedFromClientCache) {
    publishRevalidatedComponent(component, payload);
  }
}

function publishRevalidatedComponent(
  component: BootstrapComponent,
  payload: BootstrapPayload,
): void {
  // A dedicated refresh can finish while this startup publication is queued.
  if (!servedFromClientCache.has(component)) return;
  const value = payload[component];
  if (!isObject(value)) return;
  for (const [path, mappedComponent] of Object.entries(COMPONENT_BY_PATH)) {
    if (mappedComponent === component) cachePreloadedJson(path, value);
  }
  for (const listener of revalidationListeners.get(component) ?? []) listener(value);
}

async function fetchBootstrap(
  originalFetch: typeof window.fetch,
  signal?: AbortSignal,
): Promise<BootstrapPayload | null> {
  try {
    // Keep this request identical to the HTML fetch preload so the browser can
    // reuse that response instead of revalidating the same payload a second time.
    const response = signal
      ? await originalFetch("/api/dashboard/bootstrap", { signal })
      : await originalFetch("/api/dashboard/bootstrap");
    if (!response.ok) return null;
    const payload = await response.json() as BootstrapPayload;
    if (signal) readPair(payload);
    if (completeBootstrap(payload)) {
      storeBootstrap(payload);
      return payload;
    }
    return signal ? payload : null;
  } catch {
    return null;
  }
}

function readPair(payload: unknown): DashboardPair {
  if (isObject(payload)
    && isObject(payload.summary) && typeof payload.summary.ready === "boolean"
    && isObject(payload.economic) && typeof payload.economic.ready === "boolean") {
    return { summary: payload.summary, economic: payload.economic };
  }
  throw new Error("Ufullstendig NAV-grunnlag");
}

async function fetchStartupPair(
  originalFetch: typeof window.fetch,
  bootstrap: Promise<BootstrapPayload | null>,
  bootstrapController: AbortController,
): Promise<DashboardPair> {
  const fallbackController = new AbortController();
  let hedgeTimer: number | undefined;
  let timeout: number | undefined;

  const primary = bootstrap.then(readPair);
  const fallback = new Promise<DashboardPair>((resolve, reject) => {
    const startFallback = () => {
      if (hedgeTimer === undefined) return;
      window.clearTimeout(hedgeTimer);
      hedgeTimer = undefined;
      void originalFetch(NAV_PAIR_PATH, { signal: fallbackController.signal })
        .then(async (response) => {
          if (!response.ok) throw new Error(`NAV API-feil: ${response.status}`);
          return readPair(await response.json());
        })
        .then(resolve, reject);
    };
    hedgeTimer = window.setTimeout(startFallback, BOOTSTRAP_HEDGE_MS);
    void primary.catch(startFallback);
  });
  const deadline = new Promise<never>((_, reject) => {
    timeout = window.setTimeout(() => reject(new Error("Tidsavbrudd for NAV-grunnlag")), PAIR_TIMEOUT_MS);
  });

  try {
    return await Promise.race([Promise.any([primary, fallback]), deadline]);
  } finally {
    if (hedgeTimer !== undefined) window.clearTimeout(hedgeTimer);
    if (timeout !== undefined) window.clearTimeout(timeout);
    bootstrapController.abort();
    fallbackController.abort();
  }
}

function syntheticResponse(payload: object, source: "HIT" | "CLIENT_CACHE"): Response {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: {
      "Content-Type": "application/json",
      "X-Otello-Bootstrap": source
    }
  });
}

async function fetchComponentWithBootstrapFallback(
  component: BootstrapComponent,
  input: RequestInfo | URL,
  init: RequestInit | undefined,
  originalFetch: typeof window.fetch,
): Promise<Response> {
  let fallbackRequest: Promise<Response> | null = null;
  const startFallback = () => {
    fallbackRequest ??= originalFetch(input, init);
    return fallbackRequest;
  };

  let fallbackTimer: number | undefined;
  const hedgedFallback = new Promise<Response>((resolve, reject) => {
    fallbackTimer = window.setTimeout(() => {
      // Only a usable dedicated response may preempt a pending bootstrap.
      // If bootstrap also fails, bootstrapResult returns this same fallback
      // response (or rejection) so callers still receive the original error.
      void startFallback().then((response) => {
        if (response.ok) resolve(response);
      }, (error: unknown) => {
        if (error instanceof DOMException && error.name === "AbortError") reject(error);
      });
    }, component === "events" || component === "buyback" ? SECONDARY_HEDGE_MS : BOOTSTRAP_HEDGE_MS);
  });
  const bootstrapResult = bootstrapPromise!.then((payload) => {
    const componentPayload = payload?.[component];
    return isObject(componentPayload)
      ? syntheticResponse(componentPayload, "HIT")
      : startFallback();
  });

  try {
    return await Promise.race([bootstrapResult, hedgedFallback]);
  } finally {
    if (fallbackTimer !== undefined) window.clearTimeout(fallbackTimer);
  }
}

/**
 * Coalesce the first dashboard requests into one bootstrap request.
 * A bounded last-good browser copy makes repeat first paint independent of Worker cold start;
 * the network bootstrap is still started immediately and later polling uses dedicated endpoints.
 */
export function installDashboardBootstrapFetch(allowStoredResponse = true): void {
  if (installed || typeof window === "undefined") return;
  installed = true;

  const originalFetch = window.fetch.bind(window);
  const startedAt = Date.now();

  // Start revalidation before React effects issue their first API request.
  // The direct NAV and Cash routes need one winner for both components.
  const pairedStartup = !allowStoredResponse;
  let startupPairRequest: Promise<DashboardPair> | null = null;
  if (pairedStartup) pairedStartupStartedAt = startedAt;
  const bootstrapController = new AbortController();
  if (pairedStartup) {
    bootstrapPromise = fetchBootstrap(originalFetch, bootstrapController.signal);
  } else {
    bootstrapPromise = fetchBootstrap(originalFetch);
  }
  const cached = allowStoredResponse ? loadStoredBootstrap() : null;
  void bootstrapPromise.then(publishRevalidatedBootstrap);

  window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = requestUrl(input);
    const component = url && url.origin === window.location.origin && url.search === "" ? COMPONENT_BY_PATH[url.pathname] : undefined;
    const requestCache = init?.cache ?? (typeof Request !== "undefined" && input instanceof Request ? input.cache : undefined);
    const elapsed = Date.now() - startedAt;
    const canBootstrap = component != null
      && requestMethod(input, init) === "GET"
      && requestCache !== "no-store" && requestCache !== "reload" && requestCache !== "no-cache"
      && elapsed >= 0 && elapsed <= STARTUP_BOOTSTRAP_MAX_AGE_MS
      && !servedFromBootstrap.has(component);

    if (pairedStartup && (component === "summary" || component === "economic")
      && requestMethod(input, init) === "GET"
      && !(servedFromBootstrap.has("summary") && servedFromBootstrap.has("economic"))) {
      startupPairRequest ??= fetchStartupPair(originalFetch, bootstrapPromise!, bootstrapController)
        .then((pair) => {
          startupPair = pair;
          cachePreloadedJson("/api/dashboard/summary", pair.summary);
          cachePreloadedJson("/api/dashboard/economic", pair.economic);
          return pair;
        })
        .catch((error: unknown) => {
          startupPairRequest = null;
          throw error;
        });
      const pair = await startupPairRequest;
      servedFromBootstrap.add(component);
      return syntheticResponse(pair[component], "HIT");
    }

    if (!canBootstrap || component == null) {
      const response = await originalFetch(input, init);
      if (component != null && requestMethod(input, init) === "GET" && response.ok) {
        // Startup revalidation must not overwrite a completed later refresh,
        // including when a consumer remounts and subscribes again.
        servedFromClientCache.delete(component);
        servedFromBootstrap.add(component);
      }
      return response;
    }

    const cachedComponent = cached && validStoredAge(cached.storedAt) ? cached.payload[component] : undefined;
    if (isObject(cachedComponent)) {
      servedFromBootstrap.add(component);
      servedFromClientCache.add(component);
      const currentRevalidation = revalidatedBootstrap;
      if (currentRevalidation != null) {
        window.setTimeout(() => publishRevalidatedComponent(component, currentRevalidation), 0);
      }
      return syntheticResponse(cachedComponent, "CLIENT_CACHE");
    }

    const response = await fetchComponentWithBootstrapFallback(
      component,
      input,
      init,
      originalFetch,
    );
    if (response.ok) {
      servedFromBootstrap.add(component);
    }
    return response;
  };
}
