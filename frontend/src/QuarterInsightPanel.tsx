import { useState } from "react";
import { buildNextQuarterConsensus, type NextQuarterEstimate } from "./nextQuarterConsensus";
import { compareQuarterMetric, type ReportedQuarter } from "./quarterComparison";

export type QuarterSnapshot = { date: string; estimates: NextQuarterEstimate[] };
type Preview = ReturnType<typeof buildNextQuarterConsensus>;
type Result = { period: string; broker: string; published_date: string; source_url: string; metrics: { metric: string; label: string; estimate: number; actual: number; beat_miss_pct?: number | null; broker?: string | null; source_url?: string | null; estimate_published_date?: string | null }[] };
const main = [
  { metric: "revenue_mbrl", label: "Omsetning", unit: "mbrl" },
  { metric: "adjusted_ebitda_mbrl", label: "Justert EBITDA", unit: "mbrl" },
  { metric: "ebitda_margin_pct", label: "EBITDA-margin", unit: "pct" },
  { metric: "adjusted_net_income_mbrl", label: "Justert nettoresultat", unit: "mbrl" },
] as const;
const fmt = (v: number | null | undefined) => v != null && Number.isFinite(v) ? v.toLocaleString("nb-NO", { maximumFractionDigits: 1, minimumFractionDigits: 1 }) : "–";
const signed = (v: number | null | undefined, unit = "%") => v == null || !Number.isFinite(v) ? "–" : (v > 0 ? "+" : "") + fmt(v) + " " + unit;
const tone = (v: number | null | undefined) => v == null || v === 0 ? "neutral" : v > 0 ? "positive" : "negative";
const dateLabel = (v: string) => v.split("-").reverse().join(".");
const keyFor = (m: typeof main[number]) => m.metric + ":" + m.unit;
const sameBrokers = (a: string[], b: string[]) => a.length === b.length && a.every((name, i) => name === b[i]);

export default function QuarterInsightPanel({ period, preview, priorYear, snapshots, beatMiss }: {
  period?: string | null; preview: Preview; priorYear?: ReportedQuarter | null; snapshots: QuarterSnapshot[]; beatMiss: Result[];
}) {
  const [index, setIndex] = useState(1);
  const m = main[index] ?? main[1];
  const key = keyFor(m);
  const observations = preview.brokers.flatMap(b => b.values[key] ? [{ broker: b.broker, ...b.values[key] }] : []);
  const values = observations.map(b => b.value);
  const low = values.length ? Math.min(...values) : null;
  const high = values.length ? Math.max(...values) : null;
  const points = [...snapshots].sort((a,b) => a.date.localeCompare(b.date)).flatMap(snapshot => {
    const p = buildNextQuarterConsensus(snapshot.estimates);
    const avg = p.averages[key];
    return avg?.value != null ? [{ date: snapshot.date, value: avg.value, brokers: p.brokers.filter(b => b.values[key]).map(b => b.broker) }] : [];
  });
  const latest = points.at(-1);
  const daysChange = (days: number) => {
    if (!latest) return null;
    const target = Date.parse(latest.date) - days * 86400000;
    const prev = points.filter(p => Date.parse(p.date) <= target).at(-1);
    if (!prev || !sameBrokers(prev.brokers, latest.brokers)) return null;
    return m.unit === "pct" ? latest.value - prev.value : prev.value === 0 ? null : (latest.value / prev.value - 1) * 100;
  };
  const results = beatMiss.flatMap(row => row.metrics.filter(r => (r.metric === m.metric || (m.metric === "revenue_mbrl" && r.metric === "adjusted_net_revenue_mbrl")) && Number.isFinite(r.actual) && Number.isFinite(r.estimate)).map(r => ({ ...r, period: row.period, broker: r.broker ?? row.broker, source_url: r.source_url ?? row.source_url })));
  const unit = m.unit === "pct" ? "%" : "R$ mill.";
  const changeUnit = m.unit === "pct" ? "pp." : "%";
  const ys = points.map(p => p.value);
  const min = ys.length ? Math.min(...ys) : 0, max = ys.length ? Math.max(...ys) : 0;
  const pad = Math.max((max-min)*0.1, Math.abs(max)*0.01, 0.1);
  const t0 = points.length ? Date.parse(points[0].date) : 0;
  const t1 = latest ? Date.parse(latest.date) : 0;
  const x = (date: string) => 56 + (Date.parse(date)-t0)/Math.max(1,t1-t0)*286;
  const y = (v: number) => 112-(v-min+pad)/(max-min+2*pad)*96;
  return <>
    <section className="card cardStandard quarterInsightSummary">
      <div className="cardHeader"><div><span className="label">KVARTALSFORVENTNINGER</span><h2>{period ?? "Neste kvartal"}</h2></div><small>{preview.brokers.length} meglerhus med offentlig estimat</small></div>
      <div className="quarterInsightKpis">
        {main.map(metric => {
          const avg = preview.averages[keyFor(metric)];
          const estimate = { metric: metric.metric, label: metric.label, ...(metric.unit === "pct" ? { value_pct: avg?.value ?? undefined } : { value_mbrl: avg?.value ?? undefined }) };
          const comparison = compareQuarterMetric(estimate, priorYear);
          return <div key={metric.metric}><span>{metric.label}</span><strong className="numeric">{avg?.value == null ? "–" : fmt(avg.value) + (metric.unit === "pct" ? " %" : "m BRL")}</strong><small className={tone(comparison.change)}>{comparison.change == null ? "Ingen sammenlignbare fjorårstall" : signed(comparison.change, metric.unit === "pct" ? "pp." : "%") + " mot fjoråret"}</small><small>{avg?.count ? "n = " + avg.count + (avg.count === 1 ? " · enkeltmegler" : "") : "Venter på offentlig estimat"}</small></div>;
        })}
      </div>
    </section>
    <div className="quarterInsightGrid">
      <section className="card cardStandard">
        <div className="cardHeader"><div><span className="label">ESTIMATUTVIKLING</span><h2>Dokumenterte observasjoner</h2></div><select aria-label="Velg måltall" value={index} onChange={e => setIndex(Number(e.target.value))}>{main.map((metric,i) => <option key={metric.metric} value={i}>{metric.label}</option>)}</select></div>
        {points.length >= 2 ? <>
          <svg viewBox="0 0 360 155" width="100%" role="img" aria-label={m.label + " – historiske estimatobservasjoner i " + unit}>
            <text x="4" y="10" fontSize="10" fill="currentColor">{unit}</text>
            {[min-pad, (min+max)/2, max+pad].map(v => <g key={v}><line x1="56" y1={y(v)} x2="342" y2={y(v)} stroke="currentColor" opacity=".15"/><text x="50" y={y(v)+3} textAnchor="end" fontSize="10" fill="currentColor">{fmt(v)}</text></g>)}
            {points.slice(1).map((p,i) => sameBrokers(points[i].brokers,p.brokers) ? <line key={p.date} x1={x(points[i].date)} y1={y(points[i].value)} x2={x(p.date)} y2={y(p.value)} stroke="var(--ot-accent-strong)" strokeWidth="2"/> : null)}
            {points.map(p => <circle key={p.date} cx={x(p.date)} cy={y(p.value)} r="3.5" fill="var(--ot-accent-strong)"><title>{dateLabel(p.date)}: {fmt(p.value)} {unit}; {p.brokers.join(", ")}</title></circle>)}
            <text x="56" y="132" fontSize="10" fill="currentColor">{dateLabel(points[0].date)}</text><text x="342" y="132" textAnchor="end" fontSize="10" fill="currentColor">{dateLabel(latest!.date)}</text>
          </svg>
          <div className="quarterInsightKpis quarterInsightChanges">{[7,30,90].map(days => <div key={days}><span>{days} dager</span><strong className={tone(daysChange(days))}>{signed(daysChange(days), changeUnit)}</strong></div>)}</div>
        </> : <p className="consensusEmptyInline">{points.length === 1 ? "Én dokumentert observasjon. Grafen vises når flere finnes." : "Ingen lagret estimathistorikk for dette kvartalet ennå."}</p>}
        <p className="consensusNote">Kun lagrede observasjoner. Brudd i linjen ved endret meglerdekning. Endringer sammenlignes med samme meglerutvalg; ingen rekonstruert historikk.</p>
      </section>
      <section className="card cardStandard">
        <div className="cardHeader"><div><span className="label">ANALYTIKERSPREDNING</span><h2>{m.label}</h2></div><small>{unit}</small></div>
        {observations.length ? <>
          <div className="quarterInsightSpread">{observations.map(b => <div key={b.broker}><span>{b.broker}</span><meter min={Math.min(0,low!)} max={Math.max(1,high!)} value={b.value}/><strong className="numeric">{fmt(b.value)}{b.derived ? " *" : ""}</strong></div>)}</div>
          <div className="quarterInsightKpis quarterInsightChanges">{[["Lav",low],["Snitt",preview.averages[key]?.value],["Høy",high]].map(([label,v]) => <div key={String(label)}><span>{label}</span><strong>{fmt(v as number | null | undefined)}</strong></div>)}</div>
          <p className="consensusNote">{observations.length === 1 ? "Kun ett meglerhus – ingen reell spredning." : "Lik vekting per meglerhus."} * = beregnet fra kilde.</p>
        </> : <p className="consensusEmptyInline">Ingen offentlig estimatdekning for måltallet.</p>}
      </section>
    </div>
    <section className="card cardStandard quarterInsightResults">
      <div className="cardHeader"><div><span className="label">RAPPORTERT MOT FORVENTNING</span><h2>Historiske resultatavvik – {m.label}</h2></div><small>{unit}</small></div>
      {results.length ? <div className="consensusTableWrap"><table className="consensusTable"><thead><tr><th>Kvartal / meglerhus</th><th>Estimat</th><th>Rapportert</th><th>Avvik ({changeUnit})</th></tr></thead><tbody>
        {results.map((r, i) => {const change = m.unit === "pct" ? r.actual-r.estimate : r.beat_miss_pct; return <tr key={`${r.period}-${r.broker}-${i}`}><td><a href={r.source_url} target="_blank" rel="noreferrer">{r.period} · {r.broker}</a></td><td className="numeric">{fmt(r.estimate)}</td><td className="numeric">{fmt(r.actual)}</td><td className={"numeric "+tone(change)}>{signed(change,changeUnit)}</td></tr>;})}
      </tbody></table></div> : <p className="consensusEmptyInline">Ingen verifiserte historiske sammenligninger for dette måltallet.</p>}
      <p className="consensusNote">Sammenligning med dokumentert meglerestimat. Historiske enkeltmeglerestimater er ikke full markedskonsensus.</p>
    </section>
  </>;
}
