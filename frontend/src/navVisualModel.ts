export type DiscountStatistics = {
  count?: number;
  current_discount_pct?: number | null;
  median_discount_pct?: number | null;
  p10_discount_pct?: number | null;
  p90_discount_pct?: number | null;
  current_percentile?: number | null;
};

export type VisualItem = { key: string; label: string; amount?: number | null };
export type BridgeItem = { key: string; label: string; amount: number; from: number; to: number; total: boolean };

export function finite(value?: number | null): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

export function navValuation(nav?: number | null, discount?: number | null, median?: number | null) {
  // Derive price from the same NAV snapshot, avoiding a second, potentially asynchronous market quote.
  const rawPrice = finite(nav) && nav > 0 && finite(discount) ? nav * (1 - discount / 100) : null;
  const price = finite(rawPrice) && rawPrice > 0 ? rawPrice : null;
  const rawUpside = price != null && finite(nav) ? (nav / price - 1) * 100 : null;
  const rawMedianPrice = finite(nav) && nav > 0 && finite(median) ? nav * (1 - median / 100) : null;
  const rawSpread = finite(discount) && finite(median) ? discount - median : null;
  return {
    price,
    upside: finite(rawUpside) ? rawUpside : null,
    medianPrice: finite(rawMedianPrice) && rawMedianPrice >= 0 ? rawMedianPrice : null,
    spread: finite(rawSpread) ? rawSpread : null,
  };
}

export function buildNavBridge(start: number | null | undefined, end: number | null | undefined, drivers: VisualItem[]): BridgeItem[] | null {
  if (!finite(start) || !finite(end) || drivers.some((d) => !finite(d.amount))) return null;
  let running = start;
  const bars: BridgeItem[] = [{ key: "start", label: "NAV ved start", amount: start, from: 0, to: start, total: true }];
  for (const driver of drivers) {
    if (!finite(driver.amount)) return null;
    const next = running + driver.amount;
    if (!finite(next)) return null;
    bars.push({ key: driver.key, label: driver.label, amount: driver.amount, from: running, to: next, total: false });
    running = next;
  }
  // Show reconciliation explicitly rather than silently changing a driver or the ending NAV.
  const residual = end - running;
  if (!finite(residual)) return null;
  if (Math.abs(residual) > 1e-8) bars.push({ key: "bridge-reconciliation", label: "Avstemmingsdifferanse", amount: residual, from: running, to: end, total: false });
  bars.push({ key: "end", label: "NAV ved slutt", amount: end, from: 0, to: end, total: true });
  return bars;
}

export function visualDomain(values: number[]) {
  const low = Math.min(0, ...values.filter(Number.isFinite));
  const high = Math.max(0, ...values.filter(Number.isFinite));
  return { low, high: high === low ? low + 1 : high };
}

/** Scale to cumulative NAV levels, not the artificial zero origin of totals.
 * Retain zero when cumulative NAV crosses zero; otherwise explicitly truncate.
 */
export function waterfallDomain(bars: BridgeItem[]) {
  const levels = bars.flatMap(b => b.total ? [b.to] : [b.from, b.to]);
  const min = Math.min(...levels), max = Math.max(...levels);
  const span = Math.max(max - min, 0.5);
  const padding = span * 0.12;
  const roughStep = (span + 2 * padding) / 5;
  const magnitude = 10 ** Math.floor(Math.log10(roughStep));
  const step = ([1, 2, 2.5, 5, 10].find(n => n * magnitude >= roughStep) ?? 10) * magnitude;
  const low = Math.floor((min - padding) / step) * step;
  const high = Math.ceil((max + padding) / step) * step;
  const ticks = Array.from({ length: Math.round((high - low) / step) + 1 }, (_, i) => low + i * step);
  return { low, high, ticks, baseline: low > 0 ? low : high < 0 ? high : 0 };
}


/** Rounded positive NOK scale around observed price references, not a zero-based bar. */
export function navPriceScale(values: number[]) {
  const prices = values.filter(v => Number.isFinite(v) && v > 0);
  if (prices.length < 2) return null;
  const min = Math.min(...prices), max = Math.max(...prices);
  const span = Math.max(max - min, max * 0.025);
  const roughStep = span / 4;
  const magnitude = 10 ** Math.floor(Math.log10(roughStep));
  const step = ([1, 2, 2.5, 5, 10].find(n => n * magnitude >= roughStep) ?? 10) * magnitude;
  if (!Number.isFinite(step) || step <= 0) return null;
  const first = Math.max(1, Math.floor((min - span * 0.07) / step));
  const last = Math.max(first + 1, Math.ceil((max + span * 0.07) / step));
  const low = Math.min(min, first * step);
  const high = last * step;
  const ticks = Array.from({ length: last - first + 1 }, (_, i) => (first + i) * step);
  return { low, high, ticks };
}
