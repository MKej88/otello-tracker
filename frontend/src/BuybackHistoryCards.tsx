import { useId } from "react";
import { BuybackHistoricalValidation } from "./BuybackHistoricalValidation";

type Week = { period_end:string; actual_shares:number; walk_forward_prediction_shares:number };
export type HistoricalProgram = {
  id:string; start_date:string; completion_date:string|null; closure_date?:string|null; last_trade_date:string|null;
  max_shares:number|null; purchased_shares:number|null; progress_pct:number|null;
  cash_spent_nok:string|null; average_price_nok:string|null; state:string;
  start_url:string|null; completion_url:string|null; source_url:string|null; source:string;
};
export type ProgramHistoryPayload = {ready:boolean; buyback_programs?:HistoricalProgram[]};
const fmt=(n:number|string|null|undefined,d=0)=>n==null||n===""||!Number.isFinite(Number(n))?"–":Number(n).toLocaleString("nb-NO",{minimumFractionDigits:d,maximumFractionDigits:d});
const date=(s?:string|null)=>s?s.split("-").reverse().join("."):"–";
const valid=(v:number)=>Number.isFinite(v)&&v>=0;
export function BuybackBacktestChart({weeks}:{weeks:Week[]}) {
  const id=useId();
  const rows=[...weeks].filter(w=>valid(w.actual_shares)&&valid(w.walk_forward_prediction_shares)).sort((a,b)=>a.period_end.localeCompare(b.period_end)).slice(-8);
  if(!rows.length)return <p className="accuracyNote">Ikke nok modelltestdata til å vise grafen.</p>;
  const max=Math.max(1,...rows.flatMap(w=>[w.actual_shares,w.walk_forward_prediction_shares]));
  const top=20,bottom=196,left=64,width=626,step=width/rows.length,bar=Math.min(28,step*.32);
  const y=(n:number)=>bottom-(bottom-top)*n/max;
  return <div className="buybackBacktestChart">
    <svg viewBox="0 0 720 236" role="img" aria-labelledby={id}>
      <title id={id}>Faktiske kjøp mot historisk modelltest for {rows.length} uker</title>
      {[0,.25,.5,.75,1].map(p=><g key={p}><line className="buybackGraphGrid" x1={left} x2={left+width} y1={y(max*p)} y2={y(max*p)}/><text x={left-6} y={y(max*p)+4} textAnchor="end">{fmt(max*p/1000,0)}k</text></g>)}
      {rows.map((w,i)=>{const x=left+step*(i+.5);return <g key={w.period_end}>
        <title>{date(w.period_end)}: Faktisk {fmt(w.actual_shares)}, modelltest {fmt(w.walk_forward_prediction_shares)} aksjer</title>
        <rect className="buybackActualBar" x={x-bar-1} y={y(w.actual_shares)} width={bar} height={bottom-y(w.actual_shares)}/>
        <rect className="buybackModelBar" x={x+1} y={y(w.walk_forward_prediction_shares)} width={bar} height={bottom-y(w.walk_forward_prediction_shares)}/>
        <text className={i%2?"buybackMinorTick":undefined} x={x} y="216" textAnchor="middle">{date(w.period_end).slice(0,5)}</text>
      </g>;})}
    </svg>
    <div className="buybackGraphLegend"><span className="actual">Faktisk</span><span className="forecast">Historisk modelltest</span></div>
  </div>;
}
const states:Record<string,string>={CONFIRMED_COMPLETE:"Fullført",CONFIRMED_EXPIRED:"Utløpt – ikke fullført",LIMIT_REACHED_UNCONFIRMED:"Grense nådd – ikke bekreftet",CLOSED_UNCONFIRMED:"Avsluttet/utløpt – fullføring ikke bekreftet",REGISTERED_ACTIVE:"Registrert aktivt",UNKNOWN:"Uavklart"};
function sourceLink(url:string|null,label:string) {
  if(!url)return null;
  try {const u=new URL(url);return u.protocol==="https:"&&!u.username&&!u.password?<a href={u.href} target="_blank" rel="noopener noreferrer">{label}</a>:null;} catch {return null;}
}
export function BuybackProgramHistory({data,failed}:{data:ProgramHistoryPayload|null;failed:boolean}) {
  const programs=data?.buyback_programs??[];
  return <>
  <section className="card cardStandard buybackHistory buybackProgramHistory">
    <div className="cardHeader"><div><span className="label">Kapitalallokering</span><h3>Historiske tilbakekjøpsprogrammer</h3></div><span className="pill muted">{programs.length} programmer</span></div>
    {failed&&<p className="accuracyNote">Oppdatering av programhistorikken feilet. {programs.length?"Viser sist hentede data.":""}</p>}
    {programs.length?<><p className="buybackTableHint">Sveip sidelengs for alle programopplysninger.</p><div className="buybackTableWrap" role="region" aria-label="Historiske tilbakekjøpsprogrammer – rullbar tabell" tabIndex={0}><table className="buybackTable buybackProgramTable"><thead><tr><th>Programstart</th><th>Bekreftet avslutning</th><th>Status</th><th>Kjøpt / maks</th><th>Fremdrift</th><th>Snittkurs</th><th>Kapital brukt</th><th>Kilder</th></tr></thead><tbody>
      {programs.map(p=><tr key={p.id}><td>{date(p.start_date)}</td><td>{date(p.closure_date??p.completion_date)}</td><td className={p.state==="CONFIRMED_COMPLETE"?"tableGood":""}>{states[p.state]??"Uavklart"}</td><td>{fmt(p.purchased_shares)} / {fmt(p.max_shares)}</td><td>{p.progress_pct==null?"–":p.purchased_shares!==p.max_shares&&p.progress_pct>=99.95&&p.progress_pct<100?fmt(p.progress_pct,4)+" %":fmt(p.progress_pct,1)+" %"}</td><td>{p.average_price_nok==null?"–":fmt(p.average_price_nok,2)+" kr"}</td><td>{p.cash_spent_nok==null?"–":fmt(Number(p.cash_spent_nok)/1e6,2)+" mill. kr"}</td><td><div className="buybackHistoryLinks">{sourceLink(p.start_url,"Start")}{sourceLink(p.completion_url,"Fullføring")}{sourceLink(p.source_url,"Siste grunnlag")}</div></td></tr>)}
    </tbody></table></div></>:<p className="accuracyNote">{data?.ready?"Ingen registrerte programmer tilgjengelig.":failed?"Kunne ikke hente programhistorikk.":"Henter programhistorikk …"}</p>}
    <p className="accuracyNote">Én rad per registrert program. Kapital og snittkurs bygger på siste akkumulerte rapporterte beløp; manglende tall fylles ikke inn. Fullføring følger dokumentert melding eller oppnådd kjøpsgrense med kilde. Utløpte og erstattede programmer er ikke nødvendigvis 100 % gjennomført. Sluttmeldinger kan korrigere ufullstendig kjøpshistorikk; manglende sluttsummer vises ikke som om de var bekreftet.</p>
  </section>
  <BuybackHistoricalValidation/>
  </>;
}
