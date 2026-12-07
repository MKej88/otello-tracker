export type ResultSurprise = {
  period?: string | null; report_date?: string | null; result_source_url?: string | null; status?: string;
  rows?: {metric:string;label:string;unit:string;actual?:number|null;estimate?:number|null;broker_count:number;deviation?:number|null;deviation_unit:string;brokers:{broker:string;estimate:number;source_url:string;published_date?:string|null;observed_date?:string|null}[]}[];
};
const fmt=(n?:number|null)=>typeof n==="number" && Number.isFinite(n)?n.toLocaleString("nb-NO",{minimumFractionDigits:1,maximumFractionDigits:1}):"–";
const dateLabel=(s?:string|null)=>s?s.split("-").reverse().join("."):"–";
const signed=(n?:number|null,unit="%")=>n==null||!Number.isFinite(n)?"–":(n>0?"+":"")+fmt(n)+" "+unit;

export default function BemobiResultSurprise({comparison,period,failed}:{comparison?:ResultSurprise;period?:string|null;failed:boolean}) {
  const current=comparison?.period===period?comparison:undefined;
  const rows=current?.rows??[];
  const comparable=rows.filter(r=>r.deviation!=null&&Number.isFinite(r.deviation));
  const above=comparable.filter(r=>r.deviation!>0).length;
  const below=comparable.filter(r=>r.deviation!<0).length;
  const inline=comparable.length>0;
  return <section className="card cardStandard bemobiCleanSection">
    <div className="cardHeader"><div><span className="label">RESULTAT MOT FORVENTNING</span><h2>Siste rapport mot forhåndsestimater</h2></div><span className="pill numeric">{period??"–"}</span></div>
    {inline&&<p className="bemobiSurpriseOverview"><strong>{above} over</strong> · <strong>{below} under</strong> · {comparable.length-above-below} på estimat <span>({comparable.length} sammenlignbare måltall)</span></p>}
    {rows.length>0?<div className="bemobiAnalysisTableWrap"><table className="bemobiAnalysisTable bemobiSurpriseTable">
      <thead><tr><th scope="col">Måltall</th><th scope="col">Estimat</th><th scope="col">Faktisk</th><th scope="col">Avvik</th><th scope="col">Meglere</th></tr></thead>
      <tbody>{rows.map(row=><tr key={row.metric}><th scope="row">{row.label}{row.unit==="pct"?" (%)":" (mill. BRL)"}</th><td className="numeric">{fmt(row.estimate)}</td><td className="numeric">{fmt(row.actual)}</td><td className={`numeric ${row.deviation==null||row.deviation===0?"":row.deviation>0?"positive":"negative"}`}>{signed(row.deviation,row.deviation_unit==="pp"?"pp.":"%")}</td><td>{row.broker_count}</td></tr>)}</tbody>
    </table></div>:<p className="bemobiCleanNote">Ingen verifisert sammenligning tilgjengelig for siste rapport.</p>}
    {!inline&&rows.length>0&&<p className="bemobiCleanNote">Ingen sammenlignbare forhåndsestimater med dokumentert dato for siste rapport. Tidligere kvartaler brukes ikke som erstatning.</p>}
    {failed&&<p className="bemobiCleanNote">Oppdatering av meglerdata feilet. Eventuell sammenligning er fra siste vellykkede innhenting.</p>}
    {rows.some(r=>r.brokers.length>0)&&<details className="bemobiHistoryDetails"><summary>Vis meglergrunnlag og datoer</summary>
      <div className="bemobiAnalysisTableWrap"><table className="bemobiAnalysisTable"><thead><tr><th scope="col">Måltall / kilde</th><th scope="col">Estimat</th><th scope="col">Publisert</th><th scope="col">Observert</th></tr></thead><tbody>
      {rows.flatMap(r=>r.brokers.map(b=><tr key={r.metric+"-"+b.broker}><th scope="row">{r.label} · <a href={b.source_url} target="_blank" rel="noreferrer">{b.broker}</a></th><td>{fmt(b.estimate)}</td><td>{dateLabel(b.published_date)}</td><td>{dateLabel(b.observed_date)}</td></tr>))}
      </tbody></table></div>
    </details>}
    <p className="bemobiCleanNote">Lik vekt per tilgjengelig meglerhus og måltall; ett meglerhus er ikke markedskonsensus. Bare dokumenterte estimater før rapportdato. Marginavvik i prosentpoeng; øvrige avvik i prosent av absolutt estimat. {current?.result_source_url&&<a href={current.result_source_url} target="_blank" rel="noreferrer">Rapport {dateLabel(current.report_date)} →</a>}</p>
    <a className="bemobiSurpriseLink" href="#konsensus">Se hele konsensusanalysen →</a>
  </section>;
}
