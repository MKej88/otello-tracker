/**
 * Request-scoped diagnostic events from Node's built-in Undici transport.
 * Timing is intentionally transport-only: it is not an inference of Worker CPU,
 * CDN processing, DNS or TLS individually.
 *
 * No request or response headers, remote addresses or tokens are recorded.
 */
import { channel } from "node:diagnostics_channel";
import { performance } from "node:perf_hooks";

export function cloudflareColo(cfRay) {
  const match = typeof cfRay === "string"
    ? /-([A-Za-z]{3})$/.exec(cfRay.trim()) : null;
  return match ? match[1].toUpperCase() : null;
}

export function phaseDurations(points, startedAt) {
  const { createdAt, sentAt, receivedAt } = points;
  const between = (a, b) => Number.isFinite(a) && Number.isFinite(b) && b >= a
    ? Math.round(b - a) : null;
  return {
    fetchToRequestMs: between(startedAt, createdAt),
    requestToSendMs: between(createdAt, sentAt),
    sendToHeadersMs: between(sentAt, receivedAt),
  };
}

export function watchUndiciRequest(target, now = () => performance.now()) {
  const url = new URL(target);
  const expectedPath = url.pathname + url.search;
  let active = null;
  let createdAt = null;
  let sentAt = null;
  let receivedAt = null;

  function onCreate({ request }) {
    if (String(request?.origin) !== url.origin || request?.path !== expectedPath) return;
    active = request;
    createdAt = now();
    sentAt = null;
    receivedAt = null;
  }
  function onSend({ request }) {
    if (request === active) sentAt = now();
  }
  function onHeaders({ request }) {
    if (request === active) receivedAt = now();
  }
  const listeners = [
    [channel("undici:request:create"), onCreate],
    [channel("undici:client:sendHeaders"), onSend],
    [channel("undici:request:headers"), onHeaders],
  ];
  for (const [name, callback] of listeners) name.subscribe(callback);
  let closed = false;
  return {
    snapshot(startedAt) {
      return phaseDurations({ createdAt, sentAt, receivedAt }, startedAt);
    },
    close() {
      if (closed) return;
      closed = true;
      for (const [name, callback] of listeners) name.unsubscribe(callback);
    },
  };
}

/** Compare existing samples only; cached Server-Timing is not current origin
 * evidence. Same-colo HIT is an edge baseline, not an exact network clock.
 * Peer differences are descriptive, not proof of isolate initialization. */
export function originPeerComparison(api, target = "/api/news-events") {
  const fresh = new Set(["MISS", "DYNAMIC", "BYPASS"]);
  const valid = v => Number.isFinite(v) && v >= 0;
  const median = values => {
    if (!values.length) return null;
    const sorted = [...values].sort((a, b) => a - b);
    return Math.round((sorted[Math.floor((sorted.length - 1) / 2)] +
      sorted[Math.floor(sorted.length / 2)]) / 2);
  };
  const rows = Array.isArray(api) ? api : [];
  const origin = row => (row?.cfCacheStatus || []).flatMap((status, i) => {
    const colo = row.cfColo?.[i];
    const sent = row.transport?.[i]?.sendToHeadersMs;
    const fetch = row.workerTiming?.[i]?.fetchMs;
    if (!fresh.has(status) || !/^[A-Z]{3}$/.test(colo || "") ||
        !valid(sent) || !valid(fetch) || fetch > sent) return [];
    return [{ colo, index: i, sentMs: sent, fetchMs: fetch,
      remainderMs: Math.round(sent - fetch) }];
  });
  const news = rows.find(row => row.endpoint === target);
  if (!news) return [];
  return origin(news).map(sample => {
    // One median per peer avoids giving endpoints with multiple misses more weight.
    const peers = rows.filter(row => row.endpoint !== target).flatMap(row => {
      const values = origin(row).filter(p => p.colo === sample.colo).map(p => p.remainderMs);
      return values.length ? [median(values)] : [];
    });
    const hits = (news.cfCacheStatus || []).flatMap((status, i) => {
      const sent = news.transport?.[i]?.sendToHeadersMs;
      return status === "HIT" && news.cfColo?.[i] === sample.colo && valid(sent) ? [sent] : [];
    });
    return { ...sample, peerCount: peers.length, peerRemainderMedianMs: median(peers),
      hitCount: hits.length, hitSendToHeadersMedianMs: median(hits) };
  });
}
