export type HistoryPoint = { date: string; nav_per_share?: number | null; otec_price?: number | null; discount_pct?: number | null };
export type HistoryMetric = "nav_per_share" | "otec_price" | "discount_pct";
export const DAY_MS = 86_400_000;
export const finiteHistory = (n?: number | null): n is number => typeof n === "number" && Number.isFinite(n);

export function historyTime(date: string): number {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return NaN;
  const time = Date.parse(date + "T00:00:00Z");
  return Number.isFinite(time) && new Date(time).toISOString().slice(0,10) === date ? time : NaN;
}

export function orderedHistory(points: HistoryPoint[]): HistoryPoint[] {
  return [...new Map(points.filter(p => Number.isFinite(historyTime(p.date))).map(p => [p.date,p])).values()]
    .sort((a,b) => historyTime(a.date) - historyTime(b.date));
}

export function closestHistoryIndex(points: HistoryPoint[], targetTime: number): number {
  if (!points.length) return -1;
  let low = 0, high = points.length - 1;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    if (historyTime(points[mid].date) < targetTime) low = mid + 1;
    else high = mid;
  }
  return low > 0 && Math.abs(historyTime(points[low - 1].date) - targetTime) <= Math.abs(historyTime(points[low].date) - targetTime) ? low - 1 : low;
}

export function historySegments(points: HistoryPoint[], metric: HistoryMetric, fullDaily: boolean): HistoryPoint[][] {
  const result: HistoryPoint[][] = [];
  let segment: HistoryPoint[] = [];
  for (const point of points) {
    const previous = segment.at(-1);
    if (!finiteHistory(point[metric]) || (fullDaily && previous && historyTime(point.date) - historyTime(previous.date) > 7 * DAY_MS)) {
      if (segment.length) result.push(segment);
      segment = [];
    }
    if (finiteHistory(point[metric])) segment.push(point);
  }
  if (segment.length) result.push(segment);
  return result;
}

export function historyPerformance(points: HistoryPoint[]) {
  const sorted = orderedHistory(points);
  const start = sorted[0], end = sorted.at(-1);
  if (!start || !end || start.date === end.date) return null;
  const change = (a?: number | null, b?: number | null) => {
    if (!finiteHistory(a) || !finiteHistory(b) || a <= 0) return null;
    const value = (b / a - 1) * 100;
    return Number.isFinite(value) ? value : null;
  };
  return {
    start, end,
    nav: change(start.nav_per_share, end.nav_per_share),
    price: change(start.otec_price, end.otec_price),
    discount: finiteHistory(start.discount_pct) && finiteHistory(end.discount_pct) ? end.discount_pct - start.discount_pct : null,
  };
}

export function historicalScenario(nav?: number | null, discount?: number | null, price?: number | null) {
  const raw = finiteHistory(nav) && nav > 0 && finiteHistory(discount) ? nav * (1 - discount / 100) : null;
  const theoretical = finiteHistory(raw) && raw >= 0 ? raw : null;
  const change = theoretical != null && finiteHistory(price) && price > 0 ? (theoretical / price - 1) * 100 : null;
  return { theoretical, change: finiteHistory(change) ? change : null };
}
