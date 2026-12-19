import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

test("indikativ BRL/NOK fra NAV viser observasjonstidspunktet fra samme kilde", async () => {
  const responses = {
    "/api/fx/dashboard": {
      ready: true, as_of_date: "2026-12-11",
      current: { source: "NORGES_BANK", brl_nok: 1.8 },
      series: [{ date: "2026-12-11", brl_nok: 1.8 }],
    },
    "/api/dashboard/summary": {
      ready: true, brl_nok: 1.85,
      market_timestamps: { brl_nok: { source: "EXCHANGERATE_DEV", observed_at: "2026-12-14T09:15:00Z" } },
    },
  };
  const server = await createServer({
    configFile: false,
    server: { middlewareMode: true, ws: false },
    optimizeDeps: { noDiscovery: true },
    plugins: [{
      name: "fx-polling-fixture",
      enforce: "pre",
      load(id) {
        if (id.endsWith("/usePollingResource.ts")) {
          return `const responses = ${JSON.stringify(responses)};
            export function usePollingResource(url) {
              return { data: responses[url] ?? null, refreshFailed: false };
            }`;
        }
      },
    }],
  });
  try {
    const page = await server.ssrLoadModule("/src/FxPage.tsx");
    const html = renderToStaticMarkup(createElement(page.default));
    assert.match(html, /BRL\/NOK NÅ<\/span><strong[^>]*>1,8500/);
    assert.match(html, /Sist oppdatert<\/span><strong[^>]*>14\.12\.[^<]*10:15/);
  } finally {
    await server.close();
  }
});
