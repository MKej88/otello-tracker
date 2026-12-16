type Group = { count: number; gross_mbrl?: number | null };
type Window = { from: string; to: string; count: number; by_type?: Record<string, Group>; gross_mbrl?: number | null; gross_per_share_brl?: number | null; observed_yield_pct?: number | null; amounts_complete_for_rows?: boolean };
type Event = { id: string; type: string; payment_date: string; ex_date?: string | null; status: string; gross_mbrl?: number | null; gross_per_share_brl?: number | null; source_url: string; source_code: string };
export type CapitalAllocation = { ready: boolean; as_of_date?: string; ytd?: Window; ttm?: Window; events?: Event[]; observed_distribution_to_reported_ttm_pct?: number | null; reported_income_ttm_mbrl?: number | null; buybacks?: {status:string; gross_mbrl?:number|null; ttm_gross_mbrl?:number|null; as_of_date?:string; period?:string; source_url?:string; ytd_distributions_mbrl?:number|null; ttm_distributions_mbrl?:number|null; ytd_total_mbrl?:number|null; ttm_total_mbrl?:number|null; quarters?:{period:string;date:string;gross_mbrl?:number|null;ytd_mbrl?:number|null;source_url:string}[]} };
const fmt = (n?: number | null, digits=1, suffix="") => typeof n === "number" && Number.isFinite(n) ? n.toLocaleString("nb-NO",{minimumFractionDigits:digits,maximumFractionDigits:digits})+suffix : "–";
const dateLabel = (d?: string | null) => d ? d.split("-").reverse().join(".") : "–";
const labels: Record<string,string> = { DIVIDEND:"Ordinært utbytte", JCP:"Renter på egenkapital (JCP)", DISTRIBUTION:"Uspesifisert utdeling" };

export default function BemobiCapitalAllocation({data,netCash,netCashPeriod}:{data?:CapitalAllocation;netCash?:number|null;netCashPeriod?:string|null}) {
  const ytd=data?.ytd,ttm=data?.ttm, buybacks=data?.buybacks;
  return <section className="card cardStandard bemobiCleanHistory">
    <div className="cardHeader"><div><span className="label">KAPITALALLOKERING</span><h2>Utdelinger og kapitalretur</h2></div><span className="pill">{dateLabel(data?.as_of_date)}</span></div>
    {!data?.ready ? <p className="bemobiCleanNote">Venter på dokumentert utdelingshistorikk.</p> : <>
      {data.events?.filter(event => event.status === "SCHEDULED").map(event => (
        <p className="bemobiCleanNote" key={event.id}>
          <strong>Vedtatt · {labels[event.type] ?? event.type}</strong>
          {event.gross_mbrl != null && ` · ${fmt(event.gross_mbrl)} mill. BRL brutto`}
          {event.ex_date && ` · Ex-dato ${dateLabel(event.ex_date)}`}
          {` · Betalingsdato ${dateLabel(event.payment_date)} · `}
          <a href={event.source_url} target="_blank" rel="noreferrer">Kilde</a>
        </p>
      ))}
      <div className="bemobiCapitalGrid">
        <div className="bemobiTrendPanel"><h3>Dokumenterte utdelinger <small>mill. BRL, brutto</small></h3>
          <table className="bemobiCapitalTable">
            <thead><tr><th scope="col">Type</th><th scope="col">Hittil i år</th><th scope="col">Siste 12 mnd.</th></tr></thead>
            <tbody>
              {["DIVIDEND","JCP","DISTRIBUTION"].filter(kind=>kind!=="DISTRIBUTION" || (ttm?.by_type?.[kind]?.count??0)>0 || (ytd?.by_type?.[kind]?.count??0)>0).map(kind=><tr key={kind}><th scope="row">{labels[kind]}</th><td>{fmt(ytd?.by_type?.[kind]?.gross_mbrl)}</td><td>{fmt(ttm?.by_type?.[kind]?.gross_mbrl)}</td></tr>)}
              <tr><th scope="row"><strong>Sum dokumenterte utdelinger</strong></th><td><strong>{fmt(ytd?.gross_mbrl)}</strong></td><td><strong>{fmt(ttm?.gross_mbrl)}</strong></td></tr>

            </tbody>
          </table>
          <p className="bemobiCleanNote">{ytd?.count??0} registrerte utdelinger hittil i år · {ttm?.count??0} siste 12 måneder. Strek betyr ikke null.</p>
        </div>
        <div className="bemobiTrendPanel"><h3>Kontantretur og balanse</h3>
          <table className="bemobiCapitalTable"><tbody>
            <tr><th scope="row">Dokumentert brutto per aksje, 12 mnd.</th><td>{fmt(ttm?.gross_per_share_brl,3," BRL")}</td></tr>
            <tr><th scope="row">Indikativ direkteavkastning, brutto</th><td>{fmt(ttm?.observed_yield_pct,1," %")}</td></tr>
            <tr><th scope="row">Dokumenterte utdelinger / rapportert resultat TTM</th><td>{fmt(data.observed_distribution_to_reported_ttm_pct,1," %")}</td></tr>
            <tr><th scope="row">Netto kontantbeholdning {netCashPeriod??""}</th><td>{fmt(netCash,1," mill. BRL")}</td></tr>
          </tbody></table>
          <p className="bemobiCleanNote">Indikative forholdstall fra registrerte utdelinger. Betalingsperioden og regnskapsperioden kan avvike, og forholdstallet er ikke selskapets faktiske utbetalingsgrad. Historisk dekning er ikke bekreftet komplett.</p>
        </div>
      </div>
      <div className="bemobiTrendPanel bemobiBuybackPanel">
        <h3>Kapitalretur per siste rapporterte tilbakekjøpskvartal <small>{buybacks?.period??"–"} · {dateLabel(buybacks?.as_of_date)}</small></h3>
        <table className="bemobiCapitalTable">
          <thead><tr><th scope="col">Mill. BRL</th><th scope="col">Hittil i året til kvartalsslutt</th><th scope="col">12 mnd. til kvartalsslutt</th></tr></thead>
          <tbody>
            <tr><th scope="row">Dokumenterte utdelinger</th><td>{fmt(buybacks?.ytd_distributions_mbrl)}</td><td>{fmt(buybacks?.ttm_distributions_mbrl)}</td></tr>
            <tr><th scope="row">Egne tilbakekjøp (CVM)</th><td>{fmt(buybacks?.gross_mbrl)}</td><td>{fmt(buybacks?.ttm_gross_mbrl)}</td></tr>
            <tr><th scope="row"><strong>Samlet dokumentert kapitalretur</strong></th><td><strong>{fmt(buybacks?.ytd_total_mbrl)}</strong></td><td><strong>{fmt(buybacks?.ttm_total_mbrl)}</strong></td></tr>
          </tbody>
        </table>
        <p className="bemobiCleanNote">Samme sluttdato for begge komponenter. Tilbakekjøp er brutto kjøp av egne aksjer fra konsolidert kontantstrøm. Utdelinger etter kvartalsslutt inngår bare i den løpende oversikten over. {buybacks?.source_url && <a href={buybacks.source_url} target="_blank" rel="noreferrer">CVM-kilde →</a>}</p>
        <details className="bemobiHistoryDetails"><summary>Vis tilbakekjøp per kvartal</summary>
          <div className="bemobiCapitalEvents"><table className="bemobiCapitalTable"><thead><tr><th scope="col">Kvartal</th><th scope="col">Mill. BRL i kvartalet</th><th scope="col">Hittil i året</th><th scope="col">Kilde</th></tr></thead>
            <tbody>{(buybacks?.quarters??[]).map(q=><tr key={q.date}><td>{q.period}</td><td>{fmt(q.gross_mbrl)}</td><td>{fmt(q.ytd_mbrl)}</td><td><a href={q.source_url} target="_blank" rel="noreferrer">CVM →</a></td></tr>)}</tbody>
          </table></div>
        </details>
      </div>
      <details className="bemobiHistoryDetails"><summary>Vis utdelinger og kilder ({data.events?.length??0})</summary>
        <div className="bemobiCapitalEvents"><table className="bemobiCapitalTable"><thead><tr><th scope="col">Type</th><th scope="col">Betalingsdato</th><th scope="col">Status</th><th scope="col">Mill. BRL</th><th scope="col">BRL/aksje</th><th scope="col">Kilde</th></tr></thead>
        <tbody>{(data.events??[]).map(event=><tr key={event.id}><td>{labels[event.type]??event.type}</td><td>{dateLabel(event.payment_date)}</td><td>{event.status==="SCHEDULED"?"Vedtatt":event.status==="PAYMENT_DATE_PASSED"?"Betalingsdato passert":"Uavklart"}</td><td>{fmt(event.gross_mbrl)}</td><td>{fmt(event.gross_per_share_brl,3)}</td><td><a href={event.source_url} target="_blank" rel="noreferrer">{event.source_code} →</a></td></tr>)}</tbody></table></div>
      </details>
      <p className="bemobiCleanNote">Kun Bemobi-nivå, ikke Otellos andel. Brutto før kildeskatt. Utdelinger med fremtidig betalingsdato inngår ikke i summene. Kilde: registrerte CVM- og Bemobi IR-meldinger. Betalingsdato passert betyr ikke uavhengig bekreftet oppgjør.</p>
    </>}
  </section>;
}
