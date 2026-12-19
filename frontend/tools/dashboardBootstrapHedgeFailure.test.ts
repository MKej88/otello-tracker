import assert from "node:assert/strict";
import test from "node:test";

const url = "/api/dashboard/summary";
const summary = { otec_price: 18.2, otec_price_updated_at: "2026-12-18T15:25:00Z" };

test("en mislykket sikringsforespørsel avbryter ikke et gyldig bootstrap-svar", async (t) => {
  let scenario = 0;
  for (const mode of ["http-error", "network-error", "both-http-error", "both-network-error", "abort"] as const) {
    await t.test(mode, async () => {
      let finishBootstrap!: (response: Response) => void;
      const bootstrapResponse = new Promise<Response>((resolve) => { finishBootstrap = resolve; });
      const requests: string[] = [];
      let hedge!: () => void;
      const originalWindow = globalThis.window;
      const fakeWindow = {
        location: { origin: "https://otello.test" },
        localStorage: {
          getItem: () => null,
          setItem: () => undefined,
          removeItem: () => undefined,
        },
        setTimeout: (callback: () => void) => { hedge = callback; return 1; },
        clearTimeout: () => undefined,
        fetch: async (input: RequestInfo | URL) => {
          requests.push(String(input));
          if (input === "/api/dashboard/bootstrap") return bootstrapResponse;
          if (mode === "abort") throw new DOMException("Avbrutt", "AbortError");
          if (mode.endsWith("network-error")) throw new TypeError("Nettverksfeil");
          return new Response(null, { status: 503 });
        },
      };
      Object.assign(globalThis, { window: fakeWindow });
      try {
        const bootstrap = await import(`../src/dashboardBootstrapFetch.ts?hedgeFailure=${scenario++}`);
        bootstrap.installDashboardBootstrapFetch();
        const result = fakeWindow.fetch(url).then(
          (response) => ({ response }),
          (error: unknown) => ({ error }),
        );
        hedge();
        // Let the failed dedicated request settle before the slower bootstrap.
        await new Promise<void>((resolve) => setImmediate(resolve));
        const bothFail = mode.startsWith("both-");
        finishBootstrap(bothFail ? new Response(null, { status: 504 }) : Response.json({
          summary, economic: {}, quotes: {}, buyback: {}, events: {},
        }));

        const outcome = await result;
        assert.deepEqual(requests, ["/api/dashboard/bootstrap", url]);
        if (mode === "abort") {
          assert.ok("error" in outcome && outcome.error instanceof DOMException);
          assert.equal(outcome.error.name, "AbortError");
        } else if (bothFail && mode.endsWith("network-error")) {
          assert.ok("error" in outcome && outcome.error instanceof TypeError);
        } else {
          assert.ok("response" in outcome);
          assert.equal(outcome.response.status, bothFail ? 503 : 200);
          if (!bothFail) assert.deepEqual(await outcome.response.json(), summary);
        }
      } finally {
        Object.assign(globalThis, { window: originalWindow });
      }
    });
  }
});
