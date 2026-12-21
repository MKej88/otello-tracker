import assert from "node:assert/strict";
import test from "node:test";

test("starter dedikert endepunkt når bootstrap bruker for lang tid", async () => {
  let releaseBootstrap: ((value: Response) => void) | undefined;
  const blockedBootstrap = new Promise<Response>((resolve) => {
    releaseBootstrap = resolve;
  });
  const requests: string[] = [];
  const fakeWindow = {
    location: { origin: "https://otello.test" },
    localStorage: {
      getItem: () => null,
      setItem: () => undefined,
      removeItem: () => undefined,
    },
    setTimeout,
    clearTimeout,
    fetch: async (input: RequestInfo | URL) => {
      const url = String(input);
      requests.push(url);
      if (url === "/api/dashboard/bootstrap") return blockedBootstrap;
      return Response.json({ ready: true, source: "dedikert" });
    },
  };
  Object.assign(globalThis, { window: fakeWindow });

  const bootstrap = await import("../src/dashboardBootstrapFetch.ts");
  bootstrap.installDashboardBootstrapFetch();

  const response = await fakeWindow.fetch("/api/dashboard/summary");
  assert.deepEqual(await response.json(), { ready: true, source: "dedikert" });
  assert.deepEqual(requests, [
    "/api/dashboard/bootstrap",
    "/api/dashboard/summary",
  ]);

  releaseBootstrap?.(Response.json({}));
});

test("sekundære kort venter på bootstrap mens hovedtall får egne kall", async () => {
  const originalWindow = globalThis.window;
  const timers = new Map<number, { delay: number; fire: () => void }>();
  let nextId = 0;
  let finish!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => { finish = resolve; });
  const requests: string[] = [];
  const fakeWindow = {
    location: { origin: "https://otello.test" },
    setTimeout(fire: () => void, delay: number) {
      timers.set(++nextId, { delay, fire });
      return nextId;
    },
    clearTimeout(id: number) { timers.delete(id); },
    fetch: async (url: string) => {
      if (url === "/api/dashboard/bootstrap") return pending;
      requests.push(url);
      return Response.json({ source: "dedicated" });
    },
  };
  Object.assign(globalThis, { window: fakeWindow });
  try {
    const bootstrap = await import("../src/dashboardBootstrapFetch.ts?secondary");
    bootstrap.installDashboardBootstrapFetch();
    const primary = ["/api/dashboard/summary", "/api/dashboard/economic", "/api/market/quotes"];
    const responses = [...primary, "/api/overview/events", "/api/buybacks/overview-status"]
      .map((url) => fakeWindow.fetch(url));
    assert.deepEqual([...timers.values()].map(t => t.delay), [750, 750, 750, 1500, 1500]);
    for (const timer of timers.values()) if (timer.delay === 750) timer.fire();
    await Promise.all(responses.slice(0, 3));
    finish(Response.json({ summary: {}, economic: {}, quotes: {}, events: {}, buyback: {} }));
    for (const response of await Promise.all(responses.slice(3))) {
      assert.equal(response.headers.get("X-Otello-Bootstrap"), "HIT");
    }
    assert.deepEqual(requests, primary);
    assert.equal(timers.size, 0);
  } finally {
    Object.assign(globalThis, { window: originalWindow });
  }
});
