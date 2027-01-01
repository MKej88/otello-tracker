export type FocusObservation = {date: string; value: number};

export type FocusRatePath = {
  current?: number | null;
  current_year_estimate?: number | null;
  next_year_estimate?: number | null;
  expected_change_to_current_year_bp?: number | null;
  expected_change_to_next_year_bp?: number | null;
};

export function focusRatePathForYear(
  currentYear: number,
  snapshotYear: number,
  selic: Record<string, { median?: number | null }> | undefined,
  snapshot: FocusRatePath | undefined,
  currentRate?: number | null,
): FocusRatePath {
  if (currentYear === snapshotYear && snapshot) return snapshot;

  const current = snapshot?.current ?? currentRate;
  const currentEstimate = selic?.[String(currentYear)]?.median ?? null;
  const nextEstimate = selic?.[String(currentYear + 1)]?.median ?? null;
  const changeBp = (estimate: number | null) =>
    current != null && estimate != null ? (estimate - current) * 100 : null;
  return {
    current,
    current_year_estimate: currentEstimate,
    next_year_estimate: nextEstimate,
    expected_change_to_current_year_bp: changeBp(currentEstimate),
    expected_change_to_next_year_bp: changeBp(nextEstimate),
  };
}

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
