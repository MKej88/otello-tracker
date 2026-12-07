export type FocusObservation = {date: string; value: number};
const DAY = 86400000;
export function focusYAxis(points: FocusObservation[]) {
  if (!points.length) return {min: 0, max: 1, ticks: [0, 1], digits: 2};
  const low = Math.min(...points.map(p => p.value));
  const high = Math.max(...points.map(p => p.value));
  const pad = Math.max((high-low)*0.08, 0.005);
  const flatPad = high === low ? Math.max(Math.abs(high)*0.015, 0.05) : pad;
  const from = low-flatPad, to = high+flatPad;
  const raw = (to-from)/4;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = ([1, 2, 2.5, 5, 10].find(n => n*power >= raw) ?? 10)*power;
  const first = Math.floor(from/step), last = Math.ceil(to/step);
  const ticks = Array.from({length:last-first+1}, (_,i) => Number(((first+i)*step).toPrecision(12)));
  const digits = Math.min(8, Math.max(2, Math.ceil(-Math.log10(step))+1));
  return {min:ticks[0], max:ticks[ticks.length-1], ticks, digits};
}
export function focusDateTicks(first: string, last: string, count: number) {
  const start = Date.parse(first), end = Date.parse(last);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return [];
  const days = Math.round((end-start)/DAY);
  const intervals = Math.max(1, Math.min(days, count-1));
  return [...new Set(Array.from({length:intervals+1},(_,i) =>
    new Date(start+Math.round(days*i/intervals)*DAY).toISOString().slice(0,10)))];
}
export function nearestFocusIndex(points: FocusObservation[], timestamp: number) {
  if (!points.length) return -1;
  return points.reduce((best,p,i) => Math.abs(Date.parse(p.date)-timestamp) < Math.abs(Date.parse(points[best].date)-timestamp) ? i : best, 0);
}
export function focusComparison(points: FocusObservation[], days: number) {
  const latest = points[points.length-1];
  if (!latest) return null;
  const target = Date.parse(latest.date)-days*DAY;
  const previous = points.filter(p => Date.parse(p.date)<=target && Date.parse(p.date)>=target-7*DAY).at(-1);
  return previous ? {delta:latest.value-previous.value,date:previous.date,previous:previous.value,current:latest.value} : null;
}

export function focusChange(points: FocusObservation[], days: number) {
  const result = focusComparison(points, days);
  return result ? {delta:result.delta,date:result.date} : null;
}
