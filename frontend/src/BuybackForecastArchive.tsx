import { useState } from "react";
import { usePollingResource } from "./usePollingResource";
type Row = {completion_date?:string;combined_report?:{start:string;end:string;shares:number;url:string};week_start:string;week_end:string;captured_at:string|null;methodology_version:string;base_shares:number;low_shares:number|null;high_shares:number|null;actual_shares:number|null;error_shares:number|null;within_range:boolean|null;state:string;actual_url:string|null;forecast_status:string|null};
type Payload = {ready:boolean;weeks:Row[];reconstructed_weeks?:Row[];metrics:{archived_weeks:number;matched_weeks:number;wmape_pct:number|null;within_range_pct:number|null}};
const fmt=(n:number|null|undefined,d=0)=>n==null||!Number.isFinite(n)?"–":n.toLocaleString("nb-NO",{minimumFractionDigits:d,maximumFractionDigits:d});
const day=(s:string)=>s.split("-").reverse().join(".");
function timeLabel(s:string|null){if(!s)return "–";const t=new Date(s);return Number.isFinite(t.getTime())?t.toLocaleString("nb-NO",{timeZone:"Europe/Oslo",day:"2-digit",month:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit"}):"–";}
const states:Record<string,string>={MATCHED:"Avstemt",PENDING:"Avventer",UNVERIFIED:"Ikke verifisert",AMBIGUOUS:"Motstridende rapporter",RECONSTRUCTED:"Rekonstruert"};
function link(url:string|null){if(!url)return null;try{const u=new URL(url);return u.protocol==="https:"&&!u.username&&!u.password?<a href={u.href} target="_blank" rel="noopener noreferrer">Melding</a>:null;}catch{return null;}}

const period = (r: Row) => day(r.week_start) + "–" + day(r.week_end);
const signed = (n: number, digits = 0) => (n > 0 ? "+" : "") + fmt(n, digits);

function ForecastChart({ rows, simulated }: {rows: Row[]; simulated: boolean}) {
  const [selected, select] = useState<string>();
  const points = [...rows].reverse();
  const active = points.find(r => r.week_start === selected) ?? rows[0];
  const max = Math.max(1, ...points.map(r => Math.max(r.high_shares ?? 0, r.base_shares, r.actual_shares ?? 0)));
  const x = (i: number) => points.length === 1 ? 300 : 10 + i * 580 / (points.length - 1);
  const y = (n: number) => 164 - 150 * n / max;
  const series = (value: (r: Row) => number) => points.map((r,i) => x(i) + "," + y(value(r)));
  return <figure className="forecastChart">
    <figcaption>
      <strong>{period(active)}</strong>
      <span>● {simulated ? "Simulert" : "Prognose"} {fmt(active.base_shares)}</span>
      <span>● Faktisk {fmt(active.actual_shares)}</span>
      {!simulated && <span>Intervall {fmt(active.low_shares)}–{fmt(active.high_shares)}</span>}
    </figcaption>
    <svg viewBox="-82 0 682 180" role="img" aria-label="Tilbakekjøpte aksjer per rapportert uke. Alle verdier finnes i historikken.">
      {[14,89,164].map(v => <path key={v} d={`M0 ${v}H600`} stroke="var(--ot-border-soft)"/>)}
      {[0,1,2].map(i => <text key={i} x="-6" y={18+i*75} textAnchor="end" fontSize="13" fill="var(--ot-text-muted)">{fmt(max*(2-i)/2)}</text>)}
      {!simulated && <polygon fill="currentColor" opacity=".14" points={[
        ...series(r => r.high_shares ?? r.base_shares),
        ...series(r => r.low_shares ?? r.base_shares).reverse()
      ].join(" ")}/>}
      {(["base_shares","actual_shares"] as const).map(key =>
        <g key={key} color={key === "actual_shares" ? "var(--ot-positive)" : undefined}>
          <polyline points={series(r => r[key]!).join(" ")} fill="none" stroke="currentColor" strokeWidth="2"/>
          {points.map((r,i) => <circle key={r.week_start} cx={x(i)} cy={y(r[key]!)} r={active === r ? 5 : 3} fill="currentColor"/>)}
        </g>)}
      {points.map((r,i) => {
        const left = i ? (x(i-1)+x(i))/2 : 0;
        const right = i === points.length-1 ? 600 : (x(i)+x(i+1))/2;
        return <rect key={r.week_start} x={left} width={right-left} height="180" fill="transparent"
          onPointerEnter={() => select(r.week_start)} onClick={() => select(r.week_start)}/>;
      })}
    </svg>
    <div><span>{day(points[0].week_start)}</span><span>{day(rows[0].week_end)}</span></div>
  </figure>;
}

function ForecastWeek({r}: {r: Row}) {
  const actual = r.actual_shares;
  const error = r.error_shares;
  return <details className="forecastWeek">
    <summary className="forecastRow">
      <strong>{r.week_start.slice(0,7) === r.week_end.slice(0,7) ? r.week_start.slice(8)+".–"+day(r.week_end) : period(r)}{r.completion_date && <small><br/>Program avsluttet {day(r.completion_date)}</small>}</strong>
      <span data-label="Prognose">{fmt(r.base_shares)}</span>
      <span data-label="Faktisk">{actual == null ? r.combined_report ? "Samlerapport" : states[r.state] ?? r.state : fmt(actual)}</span>
      <span data-label="Avvik">{error == null ? "–" : actual ? signed(error / actual * 100, 1)+" %" : signed(error)+" aksjer"}</span>
    </summary>
    <div className="accuracyNote">
      {r.combined_report ? link(r.combined_report.url) : states[r.state] ?? r.state}{r.forecast_status === "PRICE_CAP_BLOCKED" && " · pristak"}
      {r.low_shares != null && r.high_shares != null && <> · Intervall {fmt(r.low_shares)}–{fmt(r.high_shares)}</>}
      {r.within_range != null && (r.within_range ? " · Innenfor" : " · Utenfor")}
      {error != null && <> · Avvik {signed(error)} aksjer</>}
      <br/>{r.captured_at && <>Arkivert {timeLabel(r.captured_at)} (Oslo) · </>}
      Modell {r.methodology_version} · {r.state === "RECONSTRUCTED" ? "Modellgrunnlag" : r.combined_report ? "Samlerapport" : link(r.actual_url) ?? "Ingen bekreftet kildelenke"}
    </div>
  </details>;
}

export function BuybackForecastArchive(){
  const {data,refreshFailed}=usePollingResource<Payload>("/api/buybacks/forecast-archive",120000,true);
  const [simulation, setSimulation] = useState(false);
  const [limit, setLimit] = useState(12);
  const history = data?.reconstructed_weeks ?? [];
  const simulated = simulation && history.length > 0;
  const all = [...(simulated ? history : data?.weeks ?? [])].sort((a,b)=>b.week_start.localeCompare(a.week_start));
  const rows = limit ? all.slice(0,limit) : all;
  const reports = new Map(rows.flatMap(r => r.combined_report ? [[r.combined_report.url, r.combined_report] as const] : []));
  const scored = rows.filter(r => r.actual_shares != null && r.error_shares != null && (simulated || r.state === "MATCHED"));
  const total = scored.reduce((sum,r) => sum + r.actual_shares!,0);
  const absolute = scored.reduce((sum,r) => sum + Math.abs(r.error_shares!),0);
  const hits = scored.filter(r => r.within_range).length;
  const compact = !simulated && scored.length > 0 && scored.length < 3;
  const analysis = <>
    {!simulated && rows.length > 0 && (scored.length ? <div className="buybackHeroFacts">
      <div><span>Vektet avvik</span><strong>{total ? fmt(absolute/total*100,1)+" %" : "Ingen kjøp"}</strong></div>
      <div><span>Innenfor intervallet</span><strong>{fmt(hits/scored.length*100)} %</strong><small>{hits} av {scored.length} uker</small></div>
      <div><span>Evaluerte uker</span><strong>{scored.length} av {rows.length}</strong></div>
    </div> : reports.size ? null : <p><strong>{rows.length === 1 ? "1 prognose registrert" : rows.length+" prognoser registrert"}</strong><br/>
      Vi viser treffsikkerheten når vi kan bekrefte de første rapporterte tallene for perioden.</p>)}
    {scored.length > 0 && <ForecastChart rows={scored} simulated={simulated}/>}
  </>;
  return <section className="card cardStandard buybackHistory buybackProgramHistory buybackForecastArchive">
    <div className="cardHeader">
      <div><h2>Prognosetreff</h2></div>
      {history.length > 0 && <button type="button" onClick={() => setSimulation(!simulated)}>
        {simulated ? "Tilbake til prognoser" : "Se historisk simulering"}
      </button>}
      {all.length > 12 && <select aria-label="Antall perioder" value={limit} onChange={e => setLimit(Number(e.target.value))}>
        <option value="12">Siste 12 perioder</option><option value="26">Siste 26 perioder</option><option value="0">Alle perioder</option>
      </select>}
    </div>
    {refreshFailed && <p className="accuracyNote">Kunne ikke hente prognoser. {data && "Viser siste hentede data."}</p>}
    {simulated && <p><strong>Historisk simulering</strong> · Disse estimatene er rekonstruert i ettertid og inngår ikke i prognosetreffet.</p>}
    {!rows.length && !refreshFailed && <p>{data?.ready ? "Ingen ukeprognoser er registrert ennå." : "Henter prognoser …"}</p>}
    {[...reports.values()].map(report => <p key={report.url}>
      <strong>{fmt(report.shares)} aksjer totalt {day(report.start)}–{day(report.end)}</strong> · {link(report.url)}
      <br/>Rapporten dekker flere uker. Uten bekreftede dagstall kan vi ikke beregne avvik per uke.
    </p>)}
    {!compact && analysis}
    {rows.length > 0 && <>
      <div className="forecastRow forecastHead"><span>Uke</span><span>{simulated ? "Simulert" : "Prognose"}</span><span>Faktisk</span><span>Avvik</span></div>
      {rows.map(r => <ForecastWeek key={r.week_start} r={r}/>)}
    </>}
    {scored.some(r => r.completion_date && r.completion_date < r.week_end) &&
      <p className="accuracyNote">Kjøpsgrensen ble nådd før ukeslutt. Avviket sammenligner kjøp frem til programslutt med prognosen for hele uken.</p>}
    {compact &&
      <details className="accuracyNote"><summary>Vis graf og nøkkeltall</summary>{analysis}</details>}
    <details className="accuracyNote"><summary>Hvordan beregnes prognosetreff?</summary>
      <p>Første gyldige prognose før mandag kl. 08:45 norsk tid låses. Vi bruker offisielle rapporter for samme program. Når en rapport dekker flere uker, må dagskjøpene stemme med totalsummen. Når kjøpsgrensen er nådd, teller siste uke til og med sluttdatoen. Uklare rapporter holdes utenfor.</p>
      <p>Positivt avvik betyr at prognosen var for høy. Vektet avvik er summen av absolutte avvik delt på totalt antall tilbakekjøpte aksjer. Ved null kjøp viser vi avvik i aksjer. Intervallet går fra lavt til høyt estimat.</p>
      <p>Grafen viser uker med rapporterte tall i tidsrekkefølge. Simuleringen bruker baseestimater fra modellgrunnlaget i den første lagrede prognosen.</p>
    </details>
  </section>;
}
