import { usePollingResource } from "./usePollingResource";

type Metric = {value?:number|null; change?:number|null; date?:string; source_url?:string};
type MacroMetric = Metric & {status?:string;error_kind?:string;http_status?:number|null;stale?:boolean;fallback?:boolean;source?:string;change_30d?:number|null;change_30d_pct?:number|null;reference_date_30d?:string|null};
type Focus = {median?:number|null; survey_date?:string};
type Trend = {change?:number|null; current_survey_date?:string; previous_survey_date?:string};
type Payload = {
  ready?:boolean; as_of_date?:string; snapshot_stale?:boolean; snapshot_unavailable?:boolean;
  metrics?:Record<string,Metric>;
  fx_macro?:{nok_policy_rate?:MacroMetric;brent?:MacroMetric;rate_spread_pp?:number|null};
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
  const nok=data?.fx_macro?.nok_policy_rate, brent=data?.fx_macro?.brent;
  const spread=data?.fx_macro?.rate_spread_pp;
  const sourceStatus=(m?:MacroMetric)=>{
    if(!m)return " · avventer første oppdatering";
    const reason=m.http_status!=null?`HTTP ${m.http_status}`:m.error_kind==="timeout"?"tidsavbrudd":m.error_kind==="invalid_series"?"ugyldig dataserie":m.error_kind==="fetch_failed"?"kilde utilgjengelig":m.error_kind==="old_observation"?"forsinket observasjon":"";
    if(m.fallback)return ` · reserve${m.stale?" (forsinket)":""}${reason?` · ${reason}`:""}`;
    if(m.value==null)return ` · ${reason||"mangler data"}`;
    return m.stale?" · forsinket":"";
  };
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
        <div><span><a href="https://www.norges-bank.no/tema/Statistikk/Styringsrente-daglig/" target="_blank" rel="noreferrer">Norges Banks styringsrente</a> · {dateLabel(nok?.date)}{sourceStatus(nok)}<br/><small>Endring 30d: {delta(nok?.change_30d)}</small></span><strong className="numeric">{nok?.value==null?"–":`${fmt(nok.value)} %`}</strong></div>
        <div><span>Rentedifferanse · Selic minus norsk styringsrente<br/><small>Nominelle styringsrenter · siste publiserte nivåer</small></span><strong className="numeric">{refreshFailed||spread==null?"–":delta(spread)}</strong></div>
        <div><span>Norsk rentekalender</span><a href="https://www.norges-bank.no/aktuelt/kalender/" target="_blank" rel="noreferrer">Norges Bank</a></div>
        <div><span><a href="https://fred.stlouisfed.org/series/DCOILBRENTEU" target="_blank" rel="noreferrer">Brent spot · EIA via FRED</a> · {dateLabel(brent?.date)}{sourceStatus(brent)}<br/><small>Endring 30d: {delta(brent?.change_30d_pct,"%")}</small></span><strong className="numeric">{brent?.value==null?"–":`${fmt(brent.value)} USD/fat`}</strong></div>
        <p className="fxFootnote">Rentedifferansen vises kun med gyldige, tilstrekkelig ferske rentenivåer. Brent er publisert dagspris, ikke sanntid eller futures. 30d sammenlignes med siste tilgjengelige observasjon på eller før 30 dager tilbake. Renter og råvarer viser ikke kausalitet alene.</p>
      </div>
    </div>
    <p className="fxFootnote">Brasil-data: eksisterende BCB/IBGE-snapshot. Focus er forventninger for oppgitt kalenderår, ikke gjeldende rente eller valutakurs. Kalenderdatoer er indikative dersom kilden er en estimert kalender.</p>
  </section>;
}
