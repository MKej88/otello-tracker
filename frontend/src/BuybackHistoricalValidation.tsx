import { usePollingResource } from "./usePollingResource";
type Metrics={weeks:number;wmape_pct:number|null;mae_shares:number|null;within_20_pct:number|null;bias_pct:number|null;excluded?:number};
type Year=Metrics&{year:number};
type Program=Metrics&{program_id:string;program_start:string};
type Payload={ready:boolean;kind:string;methodology_version:string;first_scored_week:string|null;last_scored_week:string|null;market_from:string|null;market_to:string|null;total:Metrics;excluded:number;reasons:Record<string,number>;years:Year[];programs:Program[]};
const fmt=(n:number|null|undefined,d=1)=>n==null||!Number.isFinite(n)?"–":n.toLocaleString("nb-NO",{minimumFractionDigits:d,maximumFractionDigits:d});
const pct=(n:number|null|undefined)=>n==null?"–":fmt(n)+" %";
const date=(s:string|null|undefined)=>s?s.split("-").reverse().join("."):"–";
const reasons:Record<string,string>={MISSING_PERIOD:"Mangler periode",NO_UNAMBIGUOUS_FULL_WEEK:"Ingen entydig helukerapport",PARTIAL_PROGRAM_WEEK:"Delvis programuke",MISSING_HISTORICAL_SHARE_LIMIT:"Historisk aksjegrense mangler",MISSING_PRIOR_CUMULATIVE:"Tidligere akkumulert kjøp mangler",NO_KNOWN_REMAINING_CAPACITY:"Ingen kjent restkapasitet",MISSING_HISTORICAL_PRICE_CAP:"Historisk pristak mangler",MISSING_ADV20:"20 handelsdager med volum mangler",MISSING_PRIOR_CLOSE:"Historisk sluttkurs mangler"};
export function BuybackHistoricalValidation(){
  const {data,refreshFailed}=usePollingResource<Payload>("/api/buybacks/historical-validation",600000,true);
  const years=data?.years??[], programs=data?.programs??[];
  const max=Math.max(1,...years.map(y=>y.wmape_pct??0));
  const cells=(r:Metrics)=><><td>{fmt(r.weeks,0)}</td><td>{fmt(r.excluded,0)}</td><td>{pct(r.wmape_pct)}</td><td>{fmt(r.mae_shares,0)}</td><td>{pct(r.within_20_pct)}</td><td>{pct(r.bias_pct)}</td></>;
  const headings=<><th>Uker testet</th><th>Utelatt</th><th>Vektet feil</th><th>MAE aksjer</th><th>Innen ±20 %</th><th>Systematisk avvik</th></>;
  return <section className="card cardStandard buybackHistory buybackProgramHistory buybackHistoricalValidation">
    <div className="cardHeader"><div><span className="label">Rekonstruert modellvalidering</span><h3>Historisk prognosetreff fra 2023</h3></div></div>
    {refreshFailed&&<p className="accuracyNote">Oppdatering feilet. {data?"Viser sist hentede data.":""}</p>}
    {data?.ready?<><div className="buybackHeroFacts"><div><span>Uker testet</span><strong>{fmt(data.total.weeks,0)}</strong></div><div><span>Vektet absolutt feil</span><strong>{pct(data.total.wmape_pct)}</strong></div><div><span>Innen ±20 %</span><strong>{pct(data.total.within_20_pct)}</strong></div><div><span>Utelatte rapportperioder</span><strong>{fmt(data.excluded,0)}</strong></div></div>
    <p className="accuracyNote">Testet periode: {date(data.first_scored_week)} – {date(data.last_scored_week)}. Tilgjengelig markedsdata: {date(data.market_from)} – {date(data.market_to)}. Modell: {data.methodology_version}.</p>
    <div className="buybackValidationBars" aria-label="Vektet prognosefeil per år">{years.map(y=><div key={y.year}><span>{y.year}</span><div className="buybackValidationTrack"><i style={{width:`${(y.wmape_pct??0)/max*100}%`}}/></div><strong>{pct(y.wmape_pct)}</strong></div>)}</div>
    <h4>Per år</h4><div className="buybackTableWrap" role="region" aria-label="Årsstatistikk – rullbar tabell" tabIndex={0}><table className="buybackTable"><thead><tr><th>År</th>{headings}</tr></thead><tbody>{years.map(y=><tr key={y.year}><td>{y.year}</td>{cells(y)}</tr>)}</tbody></table></div>
    <h4>Per tilbakekjøpsprogram</h4><div className="buybackTableWrap" role="region" aria-label="Programstatistikk – rullbar tabell" tabIndex={0}><table className="buybackTable"><thead><tr><th>Programstart</th>{headings}</tr></thead><tbody>{programs.map(p=><tr key={p.program_id}><td>{date(p.program_start)}</td>{cells(p)}</tr>)}</tbody></table></div>
    <details><summary>Datadekning og årsaker til utelatelse</summary>{Object.entries(data.reasons).map(([k,v])=><p key={k}>{reasons[k]??k}: {fmt(v,0)}</p>)}</details></>:<p className="accuracyNote">{refreshFailed?"Historisk validering er utilgjengelig.":"Henter historisk validering …"}</p>}
    <p className="accuracyNote">Dagens robuste volum- og tempomodell rekonstrueres med siste 20 forventede handelsdager, kjent kjøpshistorikk og dokumenterte mandatvilkår per foregående fredag. Pristak overkurs gir nullestimat. Kun entydige offisielle helukerapporter med kjøp testes; nullkjøpsmeldinger uten verifisert programtilknytning og uker uten rapport inngår ikke. Utelatelser gjelder registrerte rapportperioder, ikke alle kalenderuker. Historiske markedsdata kan være korrigert i ettertid. Ingen av tallene er opprinnelig arkiverte prognoser.</p>
  </section>;
}
