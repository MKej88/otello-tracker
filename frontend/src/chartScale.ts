export const CHART_DAY = 86_400_000;

export type ChartPoint = { x: number; value: number; from?: number; detail?: string; displayValue?: string };
export type ChartSample = Omit<ChartPoint, "value"> & { value?: number | null };

export function chartSegments(samples: readonly ChartSample[], maxGap = Infinity): ChartPoint[][] {
  const segments: ChartPoint[][] = [];
  let segment: ChartPoint[] = [];
  for (const sample of samples) {
    const previous = segment.at(-1);
    const valid = Number.isFinite(sample.x) && sample.value != null && Number.isFinite(sample.value);
    if (!valid || (previous && sample.x - previous.x > maxGap)) {
      if (segment.length) segments.push(segment);
      segment = [];
    }
    if (valid) segment.push({ ...sample, value: sample.value! });
  }
  if (segment.length) segments.push(segment);
  return segments;
}

export function chartYAxis(values: readonly number[], divisions: number, includeZero = false, minimumStep = 0) {
  let min = Infinity, max = -Infinity;
  for (const value of values) {
    if (!Number.isFinite(value)) continue;
    min = Math.min(min, value);
    max = Math.max(max, value);
  }
  if (!Number.isFinite(min)) { min = 0; max = 1; }
  if (includeZero) { min = Math.min(min, 0); max = Math.max(max, 0); }
  const span = max - min;
  const padding = span > 0 ? span * .05 : Math.max(Math.abs(max) * .025, .01);
  const low = includeZero && min === 0 ? 0 : min - padding;
  const high = includeZero && max === 0 && span > 0 ? 0 : max + padding;
  const rough = Math.max(minimumStep, (high - low) / divisions);
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const step = ([1, 2, 2.5, 5, 10].find(n => n * magnitude >= rough) ?? 10) * magnitude;
  const first = Math.floor(low / step), last = Math.ceil(high / step);
  const rounded = (n: number) => Number((n * step).toPrecision(12));
  return {
    min: rounded(first), max: rounded(last), step,
    ticks: Array.from({ length: last - first + 1 }, (_, i) => rounded(first + i)),
  };
}

export function chartAxisDigits(step: number): number {
  for (let digits = 0; digits < 10; digits++) {
    const scaled = step * 10 ** digits;
    if (Math.round(scaled) > 0 && Math.abs(scaled - Math.round(scaled)) < 1e-7) return digits;
  }
  return 10;
}

export function nearestChartIndex(sorted: readonly number[], target: number): number {
  if (!sorted.length) return -1;
  let low = 0, high = sorted.length - 1;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    if (sorted[mid] < target) low = mid + 1;
    else high = mid;
  }
  return low > 0 && target - sorted[low - 1] <= sorted[low] - target ? low - 1 : low;
}

export function chartDatePositions(start: number, end: number, slots: number, intraday = false): number[] {
  if (end <= start) return [start];
  const span = end - start;
  const interval = span / Math.max(1, slots - 1);
  const hour = CHART_DAY / 24;
  if (intraday || interval < 27 * CHART_DAY) {
    const unit = intraday ? hour : CHART_DAY;
    const choices = intraday ? [.25, .5, 1, 2, 3, 6, 12, 24, 48, 72] : [1, 2, 3, 7, 14, 21, 28];
    const step = (choices.find(n => n * unit >= interval * .85) ?? choices.at(-1)!) * unit;
    // Weekly ticks start on Monday. Intraday ticks use elapsed time across DST.
    const origin = !intraday && step >= 7 * CHART_DAY ? 4 * CHART_DAY : 0;
    const positions = [start];
    for (let tick = Math.ceil((start - origin) / step) * step + origin; tick < end; tick += step) {
      if (tick > start) positions.push(tick);
    }
    return [...positions, end];
  }
  const startDate = new Date(start);
  const month = startDate.getUTCFullYear() * 12 + startDate.getUTCMonth();
  const months = [1, 2, 3, 4, 6, 12, 24, 36, 60];
  const step = months.find(n => n * 30.4375 * CHART_DAY >= interval * .85) ?? 60;
  const positions = [start];
  for (let index = Math.ceil(month / step) * step; ; index += step) {
    const tick = Date.UTC(Math.floor(index / 12), index % 12, 1);
    if (tick >= end) break;
    if (tick > start) positions.push(tick);
  }
  return [...positions, end];
}
