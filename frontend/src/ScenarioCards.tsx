import { useMemo } from "react";
import { usePollingResource } from "./usePollingResource";
import { historicalSample, makeScenario, presets, projected, type Point, type ScenarioInputs } from "./navScenarios";

type Consensus = { analysts?: { target_price_brl: number }[]; coverage?: { checked_date?: string } };
type Fx = { series?: { date: string; brl_nok: number }[] };
type History = { points?: { date: string; discount_pct: number | null }[] };
const refresh = 30 * 60_000;

function sampleLabel(sample: { date: string }[]) {
  return sample.length ? `${sample[0].date} – ${sample.at(-1)?.date} (${sample.length} punkter)` : "mangler";
}

export function ScenarioCards({ inputs, date, select, format, percent }: {
  inputs: ScenarioInputs; date: string; select: (point: Point | null) => void;
  format: (v: number | null | undefined, digits?: number) => string;
  percent: (v?: number | null) => string;
}) {
  const consensus = usePollingResource<Consensus>("/api/bemobi/consensus", refresh, true);
  const fx = usePollingResource<Fx>("/api/fx/dashboard", refresh, true);
  const history = usePollingResource<History>("/api/dashboard/discount-history?days=1095&max_points=1000", refresh, true);
  const { cards, rates, discounts, targets } = useMemo(() => {
    const targets = (consensus.data?.analysts ?? []).map(a => a.target_price_brl).filter(v => Number.isFinite(v) && v > 0);
    const rates = historicalSample((fx.data?.series ?? []).filter(r => r.brl_nok > 0)
      .map(r => ({ date: r.date, value: r.brl_nok })), date);
    const discounts = historicalSample((history.data?.points ?? []).map(r => ({ date: r.date, value: r.discount_pct })), date);
    const cards = presets(targets, rates.map(r => r.value!), discounts.map(r => r.value!), inputs.currentBrlNok);
    return { cards, rates, discounts, targets };
  }, [consensus.data, fx.data, history.data, date, inputs.currentBrlNok]);

  return <section className="scenarioPresets">
    <div className="scenarioBar"><h2>Scenarioer · 12 måneder</h2>
      <button type="button" onClick={() => select(null)}>Dagens marked</button></div>
    <div className="scenarioCards">
      {cards.map(({ name, bemobiPrice, brlNok, discount }) => {
        const point = bemobiPrice !== null && brlNok !== null && discount !== null && discount < 100
          ? { bemobiPrice, brlNok, discount } : null;
        const nav = point && makeScenario(inputs, point.bemobiPrice, point.brlNok);
        const result = point && nav && projected(nav, point.discount, inputs.otecPrice);
        return <article key={name} className="card scenarioCard">
          <b>{name}</b>
          <div className="scenarioBar"><strong>{result ? format(result.price) + " kr" : "—"}</strong>
            <b className={(result?.change ?? 0) < 0 ? "scLoss" : "scGain"}>{percent(result?.change)}</b></div>
          <span>NAV {format(nav?.navPerShare)} kr · Rabatt {format(discount, 1)} %</span>
          <span>R$ {format(bemobiPrice)} · BRL/NOK {format(brlNok, 4)}</span>
          <button disabled={!point} onClick={() => select(point)}>{point ? "Tilpass forutsetninger" : "Venter på datagrunnlag"}</button>
        </article>;
      })}
    </div>
    {[consensus, fx, history].some(r => r.refreshFailed) && <p role="status">Kunne ikke oppdatere alle kilder. Tidligere verdier kan være i bruk.</p>}
    <details><summary>Se forutsetninger og datagrunnlag</summary>
      <p>Bear, Base og Bull bruker laveste, median og høyeste kursmål for Bemobi. {targets.length} kursmål, kontrollert {consensus.data?.coverage?.checked_date ?? "–"}.</p>
      <p>BRL/NOK bruker 10. persentil, dagens kurs og 90. persentil. NAV-rabatt bruker 90., 50. og 10. persentil. Vi bruker tilgjengelige observasjoner fra de siste tre årene.</p>
      <p>BRL/NOK {sampleLabel(rates)}<br/>NAV-rabatt {sampleLabel(discounts)}</p>
      <p>OTEC-kurs = NAV × (1 − antatt rabatt). Kursendring måles mot dagens OTEC uten utbytte. Scenarioene har ingen tildelt sannsynlighet.</p>
    </details>
  </section>;
}
