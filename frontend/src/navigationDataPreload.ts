const pendingJson = new Map<string, Promise<unknown>>();
const resolvedJson = new Map<string, { expiresAt: number; value: unknown }>();
const NAVIGATION_CACHE_MS = 30_000;
const NAV_PERIOD_BUNDLE_URL = "/api/dashboard/nav-periods";

type NavPeriodBundle = {
  ready?: boolean;
  periods?: Record<string, unknown>;
};

/** Keep navigation consumers in sync when a cached bootstrap is revalidated. */
export function cachePreloadedJson(url: string, value: unknown): void {
  resolvedJson.set(url, {
    expiresAt: Date.now() + NAVIGATION_CACHE_MS,
    value,
  });
}

/** Read only an already resolved preload. Keep the original expiry and request lifecycle. */
export function readPreloadedJson<T>(url: string): T | null {
  const cached = resolvedJson.get(url);
  return cached && cached.expiresAt > Date.now() ? cached.value as T : null;
}

function startJsonRequest(url: string): Promise<unknown> {
  const cached = resolvedJson.get(url);
  if (cached && cached.expiresAt > Date.now()) return Promise.resolve(cached.value);
  if (cached) resolvedJson.delete(url);

  const existing = pendingJson.get(url);
  if (existing) return existing;

  const request = fetch(url)
    .then((response) => {
      if (!response.ok) throw new Error(`API-feil: ${response.status}`);
      return response.json() as Promise<unknown>;
    })
    .then((value) => {
      // Revalidation may have replaced this response while its body was loading.
      const revalidated = resolvedJson.get(url);
      if (revalidated && revalidated.expiresAt > Date.now()) return revalidated.value;
      cachePreloadedJson(url, value);
      return value;
    })
    .catch((error: unknown) => {
      pendingJson.delete(url);
      throw error;
    })
    .finally(() => {
      if (pendingJson.get(url) === request) pendingJson.delete(url);
    });
  pendingJson.set(url, request);
  return request;
}

/**
 * Start one compact request containing every nightly materialized NAV period.
 * Each existing period URL is seeded with the same payload shape NavPageV2 already consumes.
 * If the nightly bundle is unavailable during rollout, fall back to the existing endpoint.
 */
export function preloadNavPeriodBundle(
  periodUrls: Record<string, string>,
  initialPeriodKey: string,
): void {
  const initialUrl = periodUrls[initialPeriodKey];
  const initialRequest = initialUrl == null
    ? Promise.resolve()
    : startJsonRequest(initialUrl).then(() => undefined, () => undefined);

  // The first period is visible immediately. Let its smaller response finish
  // before the all-period bundle uses bandwidth for tabs the user has not opened.
  const bundleRequest = initialRequest.then(() => startJsonRequest(NAV_PERIOD_BUNDLE_URL));
  // A repeated preload may skip every period below.
  void bundleRequest.catch(() => undefined);

  for (const [periodKey, url] of Object.entries(periodUrls)) {
    if (periodKey === initialPeriodKey) continue;
    const cached = resolvedJson.get(url);
    if (cached && cached.expiresAt > Date.now()) continue;
    if (pendingJson.has(url)) continue;

    let derivedRequest: Promise<unknown>;
    derivedRequest = bundleRequest
      .then((value) => {
        const bundle = value as NavPeriodBundle;
        const estimated = bundle.periods?.[periodKey];
        if (estimated == null) throw new Error(`Materialisert NAV-periode mangler: ${periodKey}`);
        const payload = { estimated };
        resolvedJson.set(url, {
          expiresAt: Date.now() + NAVIGATION_CACHE_MS,
          value: payload,
        });
        return payload;
      })
      .catch(async () => {
        if (pendingJson.get(url) === derivedRequest) pendingJson.delete(url);
        return startJsonRequest(url);
      })
      .finally(() => {
        if (pendingJson.get(url) === derivedRequest) pendingJson.delete(url);
      });
    pendingJson.set(url, derivedRequest);
    // Handle background failures without masking errors for callers awaiting the original.
    void derivedRequest.catch(() => undefined);
  }
}

/** Start dataarbeidet samtidig med innlasting av den kode-splittede visningen. */
export function preloadJson(url: string): void {
  void startJsonRequest(url).catch(() => undefined);
}

/** Gjenbruk navigasjonsforespørselen i stedet for å starte en duplikat. */
export async function fetchPreloadedJson<T>(url: string): Promise<T> {
  const request = startJsonRequest(url);
  try {
    return await request as T;
  } finally {
    if (pendingJson.get(url) === request) pendingJson.delete(url);
  }
}
