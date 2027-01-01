import { estimateYears } from "./bemobiAnalysisMetrics";

type Year = {
  year: number;
  revenue_mbrl?: number;
  adjusted_revenue_mbrl?: number;
  ebitda_mbrl?: number;
  adjusted_ebitda_margin_pct?: number;
  net_income_mbrl?: number;
  eps_brl?: number;
  cash_conversion_floor_pct?: number;
  fcf_mbrl?: number;
};
export type ReviewedBrokerModel = { broker: string; published_date: string; source_url: string; note?: string; years: Year[] };
const number = (value?: number) => typeof value === "number" && Number.isFinite(value) ? value.toLocaleString("nb-NO", {maximumFractionDigits: 2}) : "–";
const fields: { label: string; key: Exclude<keyof Year, "year">; suffix?: string; floor?: boolean }[] = [
  {label:"Omsetning",key:"revenue_mbrl"},
  {label:"Justert omsetning",key:"adjusted_revenue_mbrl"},
  {label:"EBITDA",key:"ebitda_mbrl"},
  {label:"Justert EBITDA-margin",key:"adjusted_ebitda_margin_pct",suffix:" %"},
  {label:"Nettoresultat",key:"net_income_mbrl"},
  {label:"EPS (BRL)",key:"eps_brl"},
  {label:"Kontantkonvertering før arbeidskapital",key:"cash_conversion_floor_pct",suffix:" %",floor:true},
  {label:"Fri kontantstrøm (FCF)",key:"fcf_mbrl"},
];
export default function ReviewedBrokerModels({ models, currentYear }: { models: ReviewedBrokerModel[]; currentYear: number }) {
  const newest = new Map<string, ReviewedBrokerModel>();
  for (const model of [...models].sort((a,b) => b.published_date.localeCompare(a.published_date))) {
    if (!newest.has(model.broker)) newest.set(model.broker,model);
  }
  const currentModels = [...newest.values()]
    .map(model => ({ ...model, years: estimateYears(model.years, currentYear) }))
    .filter(model => model.years.length > 0);
  if (!currentModels.length) return null;
  return <section className="card cardStandard consensusReviewedModels">
    <div className="cardHeader"><div><span className="label">SUPPLERENDE ÅRSMODELLER</span><h2>Flere meglerhus – separat kildegrunnlag</h2></div></div>
    <div className="consensusReviewedGrid">{currentModels.map(model => <article key={model.broker}>
      <h3>{model.broker}</h3><a href={model.source_url} target="_blank" rel="noreferrer">Rapport {model.published_date.split("-").reverse().join(".")} →</a>
      <div className="consensusTableWrap"><table className="consensusTable"><thead><tr><th>Mill. BRL der ikke annet er angitt</th>{model.years.map(y => <th key={y.year}>{y.year}E</th>)}</tr></thead><tbody>
      {fields.filter(f => f.key === "fcf_mbrl" || model.years.some(y => typeof y[f.key] === "number")).map(f => <tr key={f.key}><td>{f.label}</td>{model.years.map(y => <td key={y.year} className="numeric">{typeof y[f.key] === "number" && Number.isFinite(y[f.key]) ? (f.floor ? "> " : "") + number(y[f.key]) + (f.suffix ?? "") : "–"}</td>)}</tr>)}
      </tbody></table></div>
      <p className="consensusNote">{model.note}</p>
    </article>)}</div>
    <p className="consensusNote">Ikke et samlet konsensusestimat. Ulike regnskapsdefinisjoner, rapportdatoer og estimathorisonter holdes adskilt. Manglende tall er ukjent, ikke null.</p>
  </section>;
}
