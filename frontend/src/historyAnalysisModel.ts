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

export type DailyHistory = { ready?: boolean; observation_count?: number; points?: HistoryPoint[] };
export type RollingPoint = { date: string; median: number | null; count: number };

export function completeDailyHistory(history?: DailyHistory | null): HistoryPoint[] {
  if (!history?.ready || !history.points || history.observation_count !== history.points.length) return [];
  const points = orderedHistory(history.points);
  return points.length === history.observation_count && points.every(p => finiteHistory(p.discount_pct)) ? points : [];
}

/** Use an earlier daily lookback only when its overlapping discounts match the visible snapshot. */
export function rollingHistoryBasis(visible?: DailyHistory | null, longer?: DailyHistory | null): HistoryPoint[] {
  const selected = completeDailyHistory(visible), extended = completeDailyHistory(longer);
  if (!selected.length) return [];
  const first = selected[0].date, last = selected.at(-1)!.date;
  if (!extended.length || extended[0].date > first || extended.at(-1)!.date !== last) return selected;
  const overlap = extended.filter(p => p.date >= first);
  if (overlap.length !== selected.length || overlap.some((p,i) => p.date !== selected[i].date || p.discount_pct !== selected[i].discount_pct)) return selected;
  return extended;
}

/** Trailing calendar windows, inclusive of the observation date, never future observations.
 * Refuse incomplete warm-up and sparse windows; do not estimate from chart samples. */
export function rollingDiscountMedian(points: HistoryPoint[], days: 90 | 365): RollingPoint[] {
  const ordered = orderedHistory(points);
  if (!ordered.length) return [];
  const earliest = historyTime(ordered[0].date);
  const minimum = days === 90 ? 40 : 180;
  let start = 0;
  return ordered.map((p,i) => {
    const cutoff = historyTime(p.date) - (days - 1) * DAY_MS;
    while (start < i && historyTime(ordered[start].date) < cutoff) start++;
    const values = ordered.slice(start,i+1).map(q=>q.discount_pct).filter(finiteHistory).sort((a,b)=>a-b);
    const count = values.length;
    const middle = Math.floor(count/2);
    const median = earliest <= cutoff && count >= minimum
      ? count%2 ? values[middle] : (values[middle-1]+values[middle])/2
      : null;
    return {date:p.date,median,count};
  });
}

export type HistoryNews = {
  id: number | string; company?: string; headline?: string | null; published_at?: string | null;
  category?: string | null; category_label?: string | null; classification?: string | null;
  content_type?: string | null; source?: string | null; url?: string | null; original_url?: string | null;
};
export type HistoryEvent = {id:string;date:string;company:string;title:string;category:string;source:string;url:string|null};
export type HistoryEventGroup = {date:string;items:HistoryEvent[]};

function publicationDate(value?: string | null): string | null {
  if (!value) return null;
  if (Number.isFinite(historyTime(value))) return value;
  // Timestamps without an explicit zone are treated as source calendar dates, not invented times.
  if (!/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value)) return Number.isFinite(historyTime(value.slice(0,10))) ? value.slice(0,10) : null;
  const time = Date.parse(value);
  if (!Number.isFinite(time)) return null;
  const parts = new Intl.DateTimeFormat("en-GB",{timeZone:"Europe/Oslo",year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(new Date(time));
  return ["year","month","day"].map(kind=>parts.find(p=>p.type===kind)?.value??"").join("-");
}
function sourceLink(value?: string | null): string | null {
  if (!value) return null;
  try { const u = new URL(value); return u.protocol === "https:" || u.protocol === "http:" ? u.href : null; } catch { return null; }
}

export function historicalNewsEvents(news: HistoryNews[]): HistoryEvent[] {
  const categories = new Set(["RESULTS","DIVIDEND","JCP","BUYBACK","M_AND_A","CAPITAL","GUIDANCE"]);
  const unique = new Map<string,HistoryEvent>();
  for (const item of news) {
    if (item.content_type !== "OFFICIAL" || !["Otello","Bemobi"].includes(item.company??"") || !item.headline?.trim()) continue;
    if (!categories.has(item.category??"") && item.classification !== "CONFIRMED_IMPORTANT") continue;
    const date = publicationDate(item.published_at);
    if (!date) continue;
    const url = sourceLink(item.original_url) ?? sourceLink(item.url);
    const id = String(item.id);
    const key = url ?? (item.company+":"+date+":"+item.headline);
    if (!unique.has(key)) unique.set(key,{id,date,company:item.company!,title:item.headline,category:item.category_label??"Selskapsmelding",source:item.source??"Originalkilde",url});
  }
  return [...unique.values()].sort((a,b)=>a.date.localeCompare(b.date)||a.id.localeCompare(b.id));
}

/** Cluster crowded publication markers without changing any event's actual date. */
export function groupHistoryEvents(events: HistoryEvent[], from: string, to: string, slots = 34): HistoryEventGroup[] {
  const first = historyTime(from), last = historyTime(to);
  if (!Number.isFinite(first)||!Number.isFinite(last)||last<first) return [];
  const bins = new Map<number,HistoryEventGroup>();
  for (const item of [...events].sort((a,b)=>a.date.localeCompare(b.date))) {
    const time = historyTime(item.date);
    if (!Number.isFinite(time)||time<first||time>last) continue;
    const bin = Math.min(slots-1,Math.floor((time-first)/Math.max(1,last-first)*slots));
    const group = bins.get(bin);
    if (group) group.items.push(item);
    else bins.set(bin,{date:item.date,items:[item]});
  }
  return [...bins.values()];
}
