import { buybackDate, type BuybackProgressPoint, type Tempo } from "./buybackAnalysisModel";
import { DataChart } from "./DataChart";
import { formatNumber } from "./uiFormat";

const chartPoints = (rows: BuybackProgressPoint[]) => rows.map(point => ({ x: buybackDate(point.date)!, value: point.shares }));

export function BuybackProgressChart({ points, maximum, tempos, deadline }: {
  points: BuybackProgressPoint[]; maximum: number | null; tempos: Tempo[]; deadline?: string | null;
}) {
  if (!points.length || maximum === null || maximum <= 0) {
    return <p className="accuracyNote">Mangler sammenhengende, avstemt akkumulert kjøpshistorikk. Ingen graf beregnes fra modelltestens uker.</p>;
  }
  const projections = tempos.filter(tempo => tempo.points.length > 1);
  const actual = chartPoints(points);
  const first = actual[0].x;
  const last = Math.max(actual.at(-1)!.x, ...projections.map(tempo => buybackDate(tempo.date)!));
  const slow = projections.find(tempo => tempo.key === "slow");
  const fast = projections.find(tempo => tempo.key === "fast");
  const base = projections.find(tempo => tempo.key === "base");
  const boundary = buybackDate(deadline);
  const showDeadline = boundary != null && boundary >= first && boundary <= last;
  const forecastStyles = { slow: "forecastLow", base: "forecast", fast: "forecastHigh" } as const;

  return <DataChart size="compact" className="buybackProgressChart" label="Akkumulert tilbakekjøp"
    series={[
      { label: "Rapporterte kjøp", segments: [actual], shape: "step", tone: "positive" },
      ...projections.map(tempo => ({
        label: tempo.label + " (scenario)", segments: [chartPoints(tempo.points)], tone: "primary" as const,
        style: forecastStyles[tempo.key], markLatest: false,
      })),
    ]}
    unit="aksjer" precision={0} includeZero references={[{ value: maximum, tone: "warning" }]}
    formatAxis={(value, step) => step >= 1e6 ? formatNumber(value / 1e6, 1) + " mill."
      : step >= 1000 ? formatNumber(value / 1000, 0) + " tusen" : formatNumber(value, 0)}
    backdrop={({ x, y, top, bottom }) => <>
      {showDeadline && <line className="dataChartReference" data-tone="light" x1={x(boundary)} x2={x(boundary)} y1={top} y2={bottom} />}
      {slow && fast && <polygon className="dataChartBand" points={[...chartPoints(fast.points), ...chartPoints(slow.points).reverse()]
        .map(point => `${x(point.x)},${y(point.value)}`).join(" ")} />}
    </>}
    legend={<div className="buybackGraphLegend">
      <span className="actual">Rapporterte kjøp</span><span className="limit">Maksimalt antall</span>
      {base && <span className="forecast">Betinget normaltempo</span>}
      {(slow || fast) && <span className="band">{slow && fast ? "Lavt–høyt tempo" : slow ? "Lavt tempo" : "Høyt tempo"}</span>}
      {showDeadline && <span className="deadline">Mandatslutt</span>}
    </div>} />;
}
