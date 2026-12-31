import { useState } from "react";
import { DataChart } from "./DataChart";
import { ChartPeriodPicker } from "./ChartPeriodPicker";
import { chartSegments, CHART_DAY } from "./chartScale";

type Metric = "pe" | "ev_ebitda" | "fcf_yield";
type Point = { date: string; period?: string | null; pe?: number | null; ev_ebitda?: number | null; fcf_yield?: number | null };
type Stats = { count: number; first_date?: string | null; last_date?: string | null; latest?: number | null; median?: number | null };
export type ValuationHistory = { points?: Point[]; stats?: Partial<Record<Metric, Stats>>; requested_from?: string; requested_to?: string };
const metrics: { key: Metric; label: string; unit: string }[] = [
  {key:"pe", label:"P/E (justert)", unit:"×"}, {key:"ev_ebitda", label:"EV/EBITDA (justert)", unit:"×"}, {key:"fcf_yield", label:"Operasjonell kontantavkastning", unit:"%"}
];
const finite = (n: number | null | undefined): n is number => typeof n === "number" && Number.isFinite(n);
const format = (n: number | null | undefined, unit: string) => finite(n) ? n.toLocaleString("nb-NO", {minimumFractionDigits:1, maximumFractionDigits:1}) + (unit === "%" ? " %" : unit) : "–";
const dateLabel = (d?: string | null) => d ? d.split("-").reverse().join(".") : "–";

export default function BemobiValuationHistory({ history }: { history?: ValuationHistory }) {
  const [metric, setMetric] = useState<Metric>("pe");
  const config = metrics.find(m => m.key === metric)!;
  const points = history?.points ?? [];
  const stats = history?.stats?.[metric];
  const valid = points.filter(p => finite(p[metric]));
  const segments = chartSegments(points.map(p => ({ x: Date.parse(p.date), value: p[metric], detail: p.period ?? undefined })), 7 * CHART_DAY);
  const relative = finite(stats?.latest) && finite(stats?.median) && stats.median !== 0 ? (stats.latest / stats.median - 1) * 100 : null;
  return <section className="card cardStandard bemobiCleanHistory">
    <div className="cardHeader"><div><span className="label">HISTORISK VERDSETTELSE</span><h2>Hvordan prises Bemobi over tid?</h2></div></div>
    <ChartPeriodPicker options={metrics} selected={metric} onChange={setMetric} label="Velg verdsettelsesmål" />
    <div className="bemobiHistoryStats">
      <div><span>Siste beregnbare sluttkursobservasjon</span><strong className="numeric">{format(stats?.latest, config.unit)}</strong><span>{dateLabel(stats?.last_date)}</span></div>
      <div><span>Median for tilgjengelig periode</span><strong className="numeric">{format(stats?.median, config.unit)}</strong><span>{stats?.count ?? 0} observasjoner</span></div>
      <div><span>Avvik fra median</span><strong className="numeric">{format(relative, " %")}</strong><span>{dateLabel(stats?.first_date)} – {dateLabel(stats?.last_date)}</span></div>
    </div>
    {valid.length < 2 ? <p className="bemobiCleanNote">Ikke nok dokumenterte sluttkursobservasjoner med komplett TTM- og aksjegrunnlag for valgt nøkkeltall.</p> :
      <DataChart key={metric} label={config.label} unit={config.unit} precision={2}
        series={[{ label: config.label, segments }]}
        references={finite(stats?.median) ? [{ value: stats.median }] : undefined} />}
    <p className="bemobiCleanNote">B3-sluttkurser · stiplet linje = median. Rekonstruert fra dagens kildebelagte kvartalsfakta, ikke arkiverte historiske øyeblikksbilder. Kvartaler og aksjeantall brukes først etter dokumentert dato. Aksjeantall er sist kjente observasjon (maks. 180 dager gammel). P/E bruker justert resultat, i motsetning til rapportert P/E i tabellen over. EV krever et datert balanseanker for samme kvartal; kontantavkastning bruker justert EBITDA minus capex. Manglende data utelates, og medianen gjelder bare faktisk dekning.</p>
  </section>;
}
