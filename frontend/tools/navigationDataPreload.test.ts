import assert from "node:assert/strict";
import test from "node:test";

test("prioriterer synlig NAV-periode før bunten med øvrige perioder", async () => {
  const requests: string[] = [];
  let releaseInitial: (() => void) | undefined;
  const initialReady = new Promise<void>((resolve) => {
    releaseInitial = resolve;
  });

  Object.assign(globalThis, {
    fetch: async (input: RequestInfo | URL) => {
      const url = String(input);
      requests.push(url);
      if (url === "/api/initial") await initialReady;
      return Response.json(
        url === "/api/dashboard/nav-periods"
          ? { ready: true, periods: { later: { ready: true } } }
          : { estimated: { ready: true, period: "initial" } },
      );
    },
  });

  const preload = await import("../src/navigationDataPreload.ts");
  preload.preloadNavPeriodBundle(
    { initial: "/api/initial", later: "/api/later" },
    "initial",
  );
  const visiblePeriod = preload.fetchPreloadedJson<{ estimated: { period: string } }>(
    "/api/initial",
  );

  assert.deepEqual(requests, ["/api/initial"]);
  releaseInitial?.();
  assert.equal((await visiblePeriod).estimated.period, "initial");
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(requests, ["/api/initial", "/api/dashboard/nav-periods"]);
});

test("håndterer feil i bakgrunnen og sender fortsatt feil til aktive NAV-visninger", async () => {
  // Egen modulinstans uten den bufrede periodepakken fra forrige test.
  const preload = await import("../src/navigationDataPreload.ts?failed-bundle");
  const urls = { "1m": "/api/initial", "3m": "/api/background", "1y": "/api/annual" };
  const requests: string[] = [];
  globalThis.fetch = async (input) => {
    const url = String(input);
    requests.push(url);
    return url === urls["1m"] ? Response.json({ estimated: { ready: true } })
      : new Response(null, { status: 503 });
  };

  preload.preloadNavPeriodBundle(urls, "1m");
  // Klikk mens forhåndslastingen fra menyen fortsatt pågår.
  preload.preloadNavPeriodBundle(urls, "1m");
  await assert.rejects(preload.fetchPreloadedJson(urls["1y"]), /API-feil: 503/);
  // La testkjøreren registrere eventuelle uhåndterte feil fra den uåpnede perioden.
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.ok(requests.includes(urls["3m"]));
});

test("Brasil kan vises ved montering uten å forlenge levetiden til forhåndslastede data", async () => {
  const preload = await import("../src/navigationDataPreload.ts?initial-render");
  const url = "/api/brazil/dashboard";
  const originalNow = Date.now;
  try {
    let now = 1000;
    Date.now = () => now;
    assert.equal(preload.readPreloadedJson(url), null);
    const payload = { ready: true };
    preload.cachePreloadedJson(url, payload);
    now += 29_999;
    assert.equal(preload.readPreloadedJson(url), payload);
    now++;
    assert.equal(preload.readPreloadedJson(url), null);
  } finally {
    Date.now = originalNow;
  }
});
