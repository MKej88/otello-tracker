import { DataChart } from "./DataChart";
import { chartSegments, CHART_DAY } from "./chartScale";
import type { FocusObservation } from "./focusHistoryModel";

export function FocusHistoryChart({ points, unit, label, year }: {
  points: FocusObservation[]; unit: string; label: string; year: number;
}) {
  return <DataChart className="brazilFocusChart" label={`${label} – Focus-medianer for ${year}`} unit={unit}
    series={[{ label, tone: "secondary", segments: chartSegments(points.map(point => ({
      x: Date.parse(point.date), value: point.value,
    })), 10 * CHART_DAY) }]} />;
}
