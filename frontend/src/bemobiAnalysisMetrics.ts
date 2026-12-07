export function positiveRatio(numerator: number | null | undefined, denominator: number | null | undefined): number | null {
  return typeof numerator === "number" && Number.isFinite(numerator) && numerator > 0 &&
    typeof denominator === "number" && Number.isFinite(denominator) && denominator > 0
    ? numerator / denominator : null;
}
export function scenarioValue(eps: number | null | undefined, multiple: number, market: number | null | undefined) {
  if (typeof eps !== "number" || !Number.isFinite(eps) || eps <= 0 || !Number.isFinite(multiple) || multiple <= 0 ||
    typeof market !== "number" || !Number.isFinite(market) || market <= 0) return null;
  return { price: eps * multiple, changePct: (eps * multiple / market - 1) * 100 };
}
function indexOfQuarter(period: string) {
  const match = /^([1-4])Q(\d{2})$/.exec(period);
  return match ? Number(match[2]) * 4 + Number(match[1]) - 1 : null;
}
export function historyWindow<T extends { period: string }>(facts: T[], count: number): { period: string; fact: T | null }[] {
  const byIndex = new Map<number, T>();
  for (const fact of facts) {
    const index = indexOfQuarter(fact.period);
    if (index != null) byIndex.set(index, fact);
  }
  const indexes = [...byIndex.keys()];
  if (!indexes.length || count <= 0) return [];
  const end = Math.max(...indexes);
  const start = Math.max(Math.min(...indexes), end - count + 1);
  return Array.from({ length: end - start + 1 }, (_, offset) => {
    const index = start + offset;
    return { period: `${index % 4 + 1}Q${String(Math.floor(index / 4)).padStart(2, "0")}`, fact: byIndex.get(index) ?? null };
  });
}
export function estimateYears<T extends { year?: number | null }>(estimates: T[], priceDate?: string | null): T[] {
  const year = Number(priceDate?.slice(0, 4));
  const byYear = new Map<number, T>();
  for (const item of estimates) {
    if (typeof item.year === "number" && Number.isInteger(item.year) && item.year >= 2000 &&
        (!Number.isFinite(year) || year < 2000 || item.year >= year)) byYear.set(item.year, item);
  }
  return [...byYear.entries()].sort(([a], [b]) => a - b).map(([, item]) => item);
}
