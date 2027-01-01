import { useState } from "react";
export type HistoricalProgram = {
  id:string; start_date:string; completion_date:string|null; closure_date?:string|null; last_trade_date:string|null;
  max_shares:number|null; purchased_shares:number|null; progress_pct:number|null;
  cash_spent_nok:string|null; average_price_nok:string|null; state:string;
  start_url:string|null; completion_url:string|null; source_url:string|null; source:string;
};
export type ProgramHistoryPayload = {ready:boolean; buyback_programs?:HistoricalProgram[]};
const fmt=(n:number|string|null|undefined,d=0)=>n==null||n===""||!Number.isFinite(Number(n))?"–":Number(n).toLocaleString("nb-NO",{minimumFractionDigits:d,maximumFractionDigits:d});
const date=(s?:string|null)=>s?s.split("-").reverse().join("."):"–";
const states:Record<string,string>={CONFIRMED_COMPLETE:"Fullført",CONFIRMED_EXPIRED:"Utløpt – ikke fullført",LIMIT_REACHED_UNCONFIRMED:"Grense nådd – ikke bekreftet",CLOSED_UNCONFIRMED:"Avsluttet/utløpt – fullføring ikke bekreftet",REGISTERED_ACTIVE:"Registrert aktivt",UNKNOWN:"Uavklart"};
function sourceLink(url:string|null,label:string) {
  if(!url)return null;
  try {const u=new URL(url);return u.protocol==="https:"&&!u.username&&!u.password?<a href={u.href} target="_blank" rel="noopener noreferrer">{label}</a>:null;} catch {return null;}
}
export function BuybackProgramHistory({data,failed}:{data:ProgramHistoryPayload|null;failed:boolean}) {
  const [showAll, setShowAll] = useState(false);
  const programs=data?.buyback_programs??[];
  return (
  <section className="card cardStandard buybackHistory buybackProgramHistory">
    <div className="cardHeader"><div><h2>Historiske tilbakekjøpsprogrammer</h2></div><span className="pill muted">{programs.length} programmer</span></div>
    {failed&&<p className="accuracyNote">Oppdatering av programhistorikken feilet. {programs.length?"Viser sist hentede data.":""}</p>}
    {programs.length?<><p className="buybackTableHint">Sveip sidelengs for alle programopplysninger.</p><div className="buybackTableWrap" role="region" aria-label="Historiske tilbakekjøpsprogrammer – rullbar tabell" tabIndex={0}><table className="buybackTable buybackProgramTable"><thead><tr><th>Periode og kilder</th><th>Status</th><th>Kjøpt / maks</th><th>Fremdrift</th><th>Snittkurs</th><th>Kapital brukt</th></tr></thead><tbody>
      {(showAll ? programs : programs.slice(0,4)).map(p=>
        <tr key={p.id}>
          <td><details>
            <summary>{date(p.start_date)} – {date(p.closure_date??p.completion_date)}</summary>
            <div className="buybackHistoryLinks">{sourceLink(p.start_url,"Start")}{sourceLink(p.completion_url,"Fullføring")}{sourceLink(p.source_url,"Siste grunnlag")}</div>
            {!p.start_url && !p.completion_url && !p.source_url && "Ingen kildelenker"}
          </details></td>
          <td className={p.state==="CONFIRMED_COMPLETE"?"tableGood":""}>{states[p.state]??"Uavklart"}</td>
          <td>{fmt(p.purchased_shares)} / {fmt(p.max_shares)}</td>
          <td>{p.progress_pct==null?"–":p.purchased_shares!==p.max_shares&&p.progress_pct>=99.95&&p.progress_pct<100?fmt(p.progress_pct,4)+" %":fmt(p.progress_pct,1)+" %"}</td>
          <td>{p.average_price_nok==null?"–":fmt(p.average_price_nok,2)+" kr"}</td>
          <td>{p.cash_spent_nok==null?"–":fmt(Number(p.cash_spent_nok)/1e6,2)+" mill. kr"}</td></tr>)}
    </tbody></table></div>
    {programs.length > 4 && <button type="button" className="buybackReset" aria-expanded={showAll}
      onClick={() => setShowAll(!showAll)}>{showAll ? "Vis færre" : `Vis alle ${programs.length} programmer`}</button>}
    </>:<p className="accuracyNote">{data?.ready?"Ingen registrerte programmer tilgjengelig.":failed?"Kunne ikke hente programhistorikk.":"Henter programhistorikk …"}</p>}
    <details className="accuracyNote"><summary>Om programhistorikken</summary><p>Én rad per registrert program. Kapital og snittkurs bygger på siste akkumulerte rapporterte beløp; manglende tall fylles ikke inn. Fullføring følger dokumentert melding eller oppnådd kjøpsgrense med kilde. Utløpte og erstattede programmer er ikke nødvendigvis 100 % gjennomført. Sluttmeldinger kan korrigere ufullstendig kjøpshistorikk; manglende sluttsummer vises ikke som om de var bekreftet.</p></details>
  </section>
  );
}
