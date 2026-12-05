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
