import { usePollingResource } from "./usePollingResource";

type Result = {
  period?:string; published_date?:string; organic_fx_source_url?:string|null;
  organic_fx?:{reported_yoy_pct?:number;constant_currency_yoy_pct?:number;scope?:string;quality?:string};
};
type Payload={ready?:boolean;latest_result?:Result};
const q3Source="https://filemanager-cdn.mziq.com/published/deed72f2-beae-4c6f-b423-db57178bae31/d6585680-2620-41e0-af83-4d8f5c093765";
const valid=(n:unknown):n is number=>typeof n==="number"&&Number.isFinite(n)&&n>=-100&&n<=300;
const fmt=(n:number)=>n.toLocaleString("nb-NO",{maximumFractionDigits:2});

export function operationalFx(result?:Result) {
  if (!result?.period || !/^[1-4]Q\d{2}$/.test(result.period)) return null;
  const f=result.organic_fx;
  if(f?.quality==="OFFICIAL_RESULT_EXPLICIT_PAIR"&&valid(f.reported_yoy_pct)&&valid(f.constant_currency_yoy_pct)&&result.organic_fx_source_url?.startsWith("https://")){
    return {reported:f.reported_yoy_pct,adjusted:f.constant_currency_yoy_pct,scope:f.scope??"",source:result.organic_fx_source_url};
  }
  // Previously verified Q3 result; never reuse its values for a newer period.
  if(result.period==="3Q26")return {reported:15,adjusted:17,scope:"ekskl. Paytime",source:q3Source};
  return null;
}
export default function BemobiOperationalFxCard(){
  const {data,refreshFailed}=usePollingResource<Payload>("/api/bemobi/dashboard",10*60*1000,true);
  const result=data?.ready?data.latest_result:undefined;
  const fx=operationalFx(result);
  const gap=fx?fx.adjusted-fx.reported:null;
  const scope=fx?.scope.replace(/^excluindo |^excluding /i,"ekskl. ");
  return <article className="card fxContextCard">
    <span className="label">BEMOBI · OPERASJONELL FX</span>
    <h2>{result?.period??"Siste kvartal"}{fx?`: ${fmt(fx.reported)} % → ${fmt(fx.adjusted)} %`:""}</h2>
    {fx&&gap!=null?<><p>Organisk omsetningsvekst{scope?` (${scope})`:""} mot samme kvartal året før. Valuta{gap>0?"motvind":gap<0?"medvind":"effekt"}: {fmt(Math.abs(gap))} prosentpoeng.</p>
    <small>Kilde: <a href={fx.source} target="_blank" rel="noreferrer">Bemobis resultatrapport {result?.period}</a>{result?.published_date?` · ${result.published_date}`:""}. {result?.period==="3Q26"?"Valutamotvinden var 5 prosentpoeng i 2Q26. ":""}Effekten er separat fra NOK-omregningen av Otellos Bemobi-post.</small></>:<p>Verifisert organisk vekst og valutajustert vekst mangler for dette kvartalet. Tidligere kvartalstall overføres ikke.</p>}
    {refreshFailed&&<small role="status">Oppdatering feilet – viser siste tilgjengelige rapportgrunnlag.</small>}
  </article>;
}
