import { usePollingResource } from "./usePollingResource";

type Metric = {value?:number|null; change?:number|null; date?:string; source_url?:string};
type Focus = {median?:number|null; survey_date?:string};
type Trend = {change?:number|null; current_survey_date?:string; previous_survey_date?:string};
type Payload = {
  ready?:boolean; as_of_date?:string; snapshot_stale?:boolean; snapshot_unavailable?:boolean;
  metrics?:Record<string,Metric>;
  focus?:{ready?:boolean; values?:Record<string,Record<string,Focus>>; focus_meta?:{current_year?:number;next_year?:number;stale?:boolean;ref_date?:string}};
  focus_trend?:{comparisons?:Record<string,{points_by_year?:Record<string,Record<string,Trend>>}>};
  calendar?:Array<{date:string;kind:string;name:string;source_url:string}>;
};
const fmt=(n?:number|null,digits=2)=>n!=null&&Number.isFinite(n)?n.toLocaleString("nb-NO",{minimumFractionDigits:digits,maximumFractionDigits:digits}):"–";
const delta=(n?:number|null,unit="pp")=>n!=null&&Number.isFinite(n)?`${n>0?"+":""}${fmt(n)} ${unit}`:"–";
function dateLabel(date?:string){return date ? date.slice(0,10).split("-").reverse().join(".") : "–";}

export default function FxMacroCard(){
  const {data,refreshFailed}=usePollingResource<Payload>("/api/brazil/dashboard",30*60*1000,true);
  const selic=data?.metrics?.selic, ipca=data?.metrics?.ipca_12m;
  const year=data?.focus?.focus_meta?.next_year;
  const fx=year!=null?data?.focus?.values?.usd_brl?.[String(year)]:undefined;
  const rate=year!=null?data?.focus?.values?.selic?.[String(year)]:undefined;
  const trend=year!=null?data?.focus_trend?.comparisons?.["30d"]?.points_by_year?.[String(year)]:undefined;
  const today=new Intl.DateTimeFormat("sv-SE",{timeZone:"Europe/Oslo",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date());
  const next=(data?.calendar??[]).filter(e=>e.kind==="copom"&&e.date>today).sort((a,b)=>a.date.localeCompare(b.date))[0];
  const stale=refreshFailed||data?.snapshot_stale||data?.snapshot_unavailable||data?.focus?.focus_meta?.stale;
  return <section className="card fxPositionCard">
    <div className="fxSectionHead compact"><div><span className="label">MAKRO OG VALUTA</span><h2>Renter, inflasjon og forventninger</h2></div><a href="#brasil">Brasil →</a></div>
    {stale?<p className="fxFootnote" role="status">Makrogrunnlaget er forsinket eller kunne ikke oppdateres. Datoer vises per observasjon.</p>:null}
    <div className="fxTwoColumn fxContextGrid">
      <div className="fxPositionRows">
        <div><span>Selic · {dateLabel(selic?.date)}<br/><small>Endring siden forrige observasjon: {delta(selic?.change)}</small></span><strong className="numeric">{fmt(selic?.value)} %</strong></div>
        <div><span>IPCA, siste 12 måneder · {dateLabel(ipca?.date)}<br/><small>Endring: {delta(ipca?.change)}</small></span><strong className="numeric">{fmt(ipca?.value)} %</strong></div>
        <div><span>Focus Selic · utgangen av {year??"–"}<br/><small>30d revisjon: {delta(trend?.selic?.change)} · {dateLabel(rate?.survey_date)}</small></span><strong className="numeric">{fmt(rate?.median)} %</strong></div>
        <div><span>Focus USD/BRL · utgangen av {year??"–"}<br/><small>30d revisjon: {delta(trend?.usd_brl?.change,"BRL/USD")} · {dateLabel(fx?.survey_date)}</small></span><strong className="numeric">{fmt(fx?.median)}</strong></div>
        <div><span>Neste brasilianske rentebeslutning</span><strong>{next?<a href={next.source_url} target="_blank" rel="noreferrer">{dateLabel(next.date)}</a>:"–"}</strong></div>
      </div>
      <div className="fxPositionRows">
        <div><span>Norges Banks styringsrente</span><a href="https://www.norges-bank.no/tema/Statistikk/Styringsrente-daglig/" target="_blank" rel="noreferrer">Offisiell kilde</a></div>
        <div><span>Rentedifferanse BRL/NOK</span><strong>Ikke beregnet</strong></div>
        <div><span>Norsk rentekalender</span><a href="https://www.norges-bank.no/aktuelt/kalender/" target="_blank" rel="noreferrer">Norges Bank</a></div>
        <div><span>Brent spot · USD/fat</span><a href="https://www.eia.gov/dnav/pet/hist/rbrteD.htm" target="_blank" rel="noreferrer">EIA</a></div>
        <p className="fxFootnote">Norsk rente og Brent er foreløpig kildelenker, ikke integrerte kursserier. Ingen beregnet rentedifferanse før begge rentenivåer kan verifiseres. Renter og råvarer kan påvirke valutaene, men viser ikke kausalitet alene.</p>
      </div>
    </div>
    <p className="fxFootnote">Brasil-data: eksisterende BCB/IBGE-snapshot. Focus er forventninger for oppgitt kalenderår, ikke gjeldende rente eller valutakurs. Kalenderdatoer er indikative dersom kilden er en estimert kalender.</p>
  </section>;
}
