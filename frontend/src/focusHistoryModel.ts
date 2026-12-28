export type FocusObservation = {date: string; value: number};
const DAY = 86400000;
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
