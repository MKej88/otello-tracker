import { useEffect, useRef, useState } from "react";

type Metric = "pe" | "ev_ebitda" | "fcf_yield";
type Point = { date: string; period?: string | null; pe?: number | null; ev_ebitda?: number | null; fcf_yield?: number | null };
type Stats = { count: number; first_date?: string | null; last_date?: string | null; latest?: number | null; median?: number | null };
export type ValuationHistory = { points?: Point[]; stats?: Partial<Record<Metric, Stats>>; requested_from?: string; requested_to?: string };
const metrics: { key: Metric; label: string; unit: string }[] = [
  {key:"pe", label:"P/E (justert)", unit:"x"}, {key:"ev_ebitda", label:"EV/EBITDA (justert)", unit:"x"}, {key:"fcf_yield", label:"Operasjonell kontantavkastning", unit:"%"}
];
const finite = (n: number | null | undefined): n is number => typeof n === "number" && Number.isFinite(n);
const format = (n: number | null | undefined, unit: string) => finite(n) ? n.toLocaleString("nb-NO", {minimumFractionDigits:1, maximumFractionDigits:1}) + unit : "–";
const dateLabel = (d?: string | null) => d ? d.split("-").reverse().join(".") : "–";
const timestamp = (d: string) => Date.parse(d + "T00:00:00Z");

export default function BemobiValuationHistory({ history }: { history?: ValuationHistory }) {
  const [metric, setMetric] = useState<Metric>("pe");
  const [width, setWidth] = useState(500);
  const plot = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!plot.current || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(entries => {
      const w = entries[0]?.contentRect.width;
      if (w && w > 0) setWidth(Math.max(240, Math.floor(w)));
    });
    observer.observe(plot.current);
    return () => observer.disconnect();
  }, [history]);
  const config = metrics.find(m => m.key === metric)!;
  const points = history?.points ?? [];
  const stats = history?.stats?.[metric];
  const valid = points.filter(p => finite(p[metric]));
  const values = valid.map(p => p[metric] as number);
  const rawMin = Math.min(...values), rawMax = Math.max(...values);
  const pad = Math.max(.3, (rawMax - rawMin) * .15);
  const min = rawMin - pad, max = rawMax + pad;
  const t0 = timestamp(valid[0]?.date ?? ""), t1 = timestamp(valid.at(-1)?.date ?? "");
  const x = (d: string) => 44 + (timestamp(d) - t0) / (t1 - t0 || 1) * (width - 60);
  const y = (n: number) => 144 - (n - min) / (max - min) * 122;
  const ticks = [min, (min + max) / 2, max];
  const segments = points.flatMap((p,i) => {
    const previous = points[i-1], a = previous?.[metric], b = p[metric];
    return previous && finite(a) && finite(b) && timestamp(p.date) - timestamp(previous.date) <= 7 * 86400000
      ? [{ x1:x(previous.date), y1:y(a), x2:x(p.date), y2:y(b) }] : [];
  });
  const tickPoints = [...new Map([0, .25, .5, .75, 1].map(f => {
    const p = valid[Math.round(f * (valid.length - 1))]; return [p?.date, p];
  })).values()].filter((p): p is Point => !!p);
  const last = valid.at(-1);
  const relative = finite(stats?.latest) && finite(stats?.median) && stats.median !== 0 ? (stats.latest / stats.median - 1) * 100 : null;
  return <section className="card cardStandard bemobiCleanHistory">
    <div className="cardHeader"><div><span className="label">HISTORISK VERDSETTELSE</span><h2>Hvordan prises Bemobi over tid?</h2></div></div>
    <div className="bemobiHistoryControls" aria-label="Velg verdsettelsesmål">
      {metrics.map(m => <button type="button" key={m.key} aria-pressed={m.key === metric} onClick={() => setMetric(m.key)}>{m.label}</button>)}
    </div>
    <div className="bemobiHistoryStats">
      <div><span>Siste beregnbare sluttkursobservasjon</span><strong className="numeric">{format(stats?.latest, config.unit)}</strong><span>{dateLabel(stats?.last_date)}</span></div>
      <div><span>Median for tilgjengelig periode</span><strong className="numeric">{format(stats?.median, config.unit)}</strong><span>{stats?.count ?? 0} observasjoner</span></div>
      <div><span>Avvik fra median</span><strong className="numeric">{format(relative, " %")}</strong><span>{dateLabel(stats?.first_date)} – {dateLabel(stats?.last_date)}</span></div>
    </div>
    <div className="bemobiHistoricalPlot" ref={plot}>
      {valid.length < 2 ? <p className="bemobiCleanNote">Ikke nok dokumenterte sluttkursobservasjoner med komplett TTM- og aksjegrunnlag for valgt nøkkeltall.</p> :
      <svg viewBox={`0 0 ${width} 180`} role="img" aria-label={`${config.label}, ${dateLabel(stats?.first_date)} til ${dateLabel(stats?.last_date)}`}>
        {ticks.map(t => <g key={t}><line className="bemobiChartGrid" x1={44} x2={width-16} y1={y(t)} y2={y(t)} /><text className="bemobiChartAxis" x={38} y={y(t)+3} textAnchor="end">{format(t,config.unit)}</text></g>)}
        {finite(stats?.median) && <line className="bemobiHistoricalMedian" x1={44} x2={width-16} y1={y(stats.median)} y2={y(stats.median)} />}
        {segments.map((s,i) => <line key={i} className="bemobiTrendLine" {...s} />)}
        {last && finite(last[metric]) && <circle className="bemobiChartBar" cx={x(last.date)} cy={y(last[metric] as number)} r={3}><title>{dateLabel(last.date)}: {format(last[metric],config.unit)}</title></circle>}
        {tickPoints.map(p => <text key={p.date} className="bemobiChartAxis" x={x(p.date)} y={164} textAnchor={p.date === valid[0].date ? "start" : p.date === last?.date ? "end" : "middle"}>{dateLabel(p.date).slice(0,5)}</text>)}
      </svg>}
    </div>
    <p className="bemobiCleanNote">B3-sluttkurser · stiplet linje = median. Rekonstruert fra dagens kildebelagte kvartalsfakta, ikke arkiverte historiske øyeblikksbilder. Kvartaler og aksjeantall brukes først etter dokumentert dato. Aksjeantall er sist kjente observasjon (maks. 180 dager gammel). P/E bruker justert resultat, i motsetning til rapportert P/E i tabellen over. EV krever et datert balanseanker for samme kvartal; kontantavkastning bruker justert EBITDA minus capex. Manglende data utelates, og medianen gjelder bare faktisk dekning.</p>
  </section>;
}
