import MobileDetails from "./MobileDetails";
import { useEffect, useRef, useState } from "react";
import BemobiResultSurprise, { type ResultSurprise } from "./BemobiResultSurprise";
import BemobiCapitalAllocation, { type CapitalAllocation } from "./BemobiCapitalAllocation";
import BemobiValuationHistory, { type ValuationHistory } from "./BemobiValuationHistory";
import { fetchPreloadedJson } from "./navigationDataPreload";
import LoadingPlaceholder from "./LoadingPlaceholder";
import ResourceNotice from "./ResourceNotice";
import { usePageUpdate } from "./pageUpdateStatus";
import { kpiResultPeriod, resolveAdjustedEbitdaMargin } from "./bemobiKpiMetrics";
import { historyWindow, scenarioValue, positiveRatio, estimateYears } from "./bemobiAnalysisMetrics";
import "./bemobi-page.css";

type ValuationSourceQuarter = {
  period: string;
  adjusted_net_income_mbrl?: number | null;
  adjusted_ebitda_mbrl?: number | null;
  adjusted_cash_generation_mbrl?: number | null;
  harmonized_net_revenue_mbrl?: number | null;
  reported_revenue_mbrl?: number | null;
  reported_ebit_mbrl?: number | null;
  reported_net_income_parent_mbrl?: number | null;
  reported_operating_cash_flow_mbrl?: number | null;
  reported_capex_cash_outflow_mbrl?: number | null;
  reported_net_debt_mbrl?: number | null;
  source_url?: string | null;
  harmonized_net_revenue_source_url?: string | null;
};

type ForwardEstimate = {
  year?: number | null;
  net_income_mbrl?: number | null;
  ebitda_mbrl?: number | null;
  net_debt_mbrl?: number | null;
  market_cap_mbrl?: number | null;
  enterprise_value_mbrl?: number | null;
  pe?: number | null;
  earnings_yield_pct?: number | null;
  ev_ebitda?: number | null;
};

type BemobiConsensus = {
  ready: boolean;
  result_surprise?: ResultSurprise;
  broker_estimates?: {
    source?: string | null;
    source_url?: string | null;
    published_date?: string | null;
    year_range?: string | null;
    years?: ForwardEstimate[];
  };
};

type BemobiDashboard = {
  ready: boolean;
  reason?: string;
  market?: {
    price_brl?: number | null;
    price_date?: string | null;
    price_source?: string | null;
  };
  otello?: { bemobi_total_shares?: number | null };
  capital_allocation?: CapitalAllocation;
  valuation?: {
    period?: string | null;
    market_cap_mbrl?: number | null;
    net_cash_mbrl?: number | null;
    pe_ttm?: number | null;
    adjusted_fcf_yield_pct?: number | null;
    ev_ebit_ttm?: number | null;
    history_quarters?: ValuationSourceQuarter[];
    historical_valuation?: ValuationHistory;
    adjusted_eps_ttm_brl?: number | null;
    ev_anchor_period?: string | null;
    ev_anchor_is_current?: boolean | null;
    source_quarters?: ValuationSourceQuarter[];
  };
  latest_result?: {
    period?: string | null;
    period_end?: string | null;
    published_date?: string | null;
    adjusted_net_revenue_mbrl?: number | null;
    adjusted_net_revenue_yoy_pct?: number | null;
    adjusted_ebitda_mbrl?: number | null;
    adjusted_ebitda_yoy_pct?: number | null;
    adjusted_ebitda_margin_pct?: number | null;
    adjusted_net_income_mbrl?: number | null;
    adjusted_net_income_yoy_pct?: number | null;
    ebitda_less_capex_mbrl?: number | null;
    cash_conversion_pct?: number | null;
    payments_yoy_pct?: number | null;
    saas_yoy_pct?: number | null;
    source_code?: string | null;
    source_url?: string | null;
  };
  next_report?: {
    period?: string | null;
    date?: string | null;
    date_quality?: string | null;
    label?: string | null;
    source_url?: string | null;
  };
};

const AUTO_REFRESH_MS = 2 * 60 * 1000;

function value(input: number | null | undefined, digits = 1) {
  if (input == null || !Number.isFinite(input)) return "–";
  return input.toLocaleString("nb-NO", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function signedPct(input: number | null | undefined, digits = 1) {
  if (input == null || !Number.isFinite(input)) return "–";
  return `${input > 0 ? "+" : ""}${value(input, digits)} %`;
}

function dateLabel(input?: string | null) {
  if (!input) return "–";
  const [year, month, day] = input.split("-");
  return year && month && day ? `${day}.${month}.${year}` : input;
}

function quarterIndex(period: string) {
  const match = /^([1-4])Q(\d{2})$/.exec(period.trim());
  if (!match) return null;
  return (2000 + Number(match[2])) * 4 + Number(match[1]) - 1;
}

function completeTtm(
  quarters: ValuationSourceQuarter[],
  field: keyof ValuationSourceQuarter,
) {
  if (quarters.length !== 4) return null;
  const indexes = quarters.map((quarter) => quarterIndex(quarter.period));
  if (indexes.some((current, index) => (
    current == null || (index > 0 && current !== Number(indexes[index - 1]) + 1)
  ))) return null;
  const values = quarters.map((quarter) => quarter[field]);
  if (values.some((item) => typeof item !== "number" || !Number.isFinite(item))) return null;
  return values.reduce<number>((sum, item) => sum + Number(item), 0);
}

function metricTone(input: number | null | undefined) {
  if (input == null || !Number.isFinite(input) || input === 0) return "";
  return input > 0 ? "positive" : "negative";
}

function QuarterChart({ title, unit, points }: { title: string; unit: string; points: { period: string; amount: number | null }[] }) {
  const panel = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(360);
  useEffect(() => {
    const node = panel.current;
    if (!node || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(entries => {
      const measured = entries[0]?.contentRect.width;
      if (measured && measured > 0) setWidth(Math.max(240, Math.floor(measured)));
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  const amounts = points.flatMap(p => p.amount == null || !Number.isFinite(p.amount) ? [] : [p.amount]);
  const isMargin = unit === "%";
  const rawLow = Math.min(0, ...amounts), rawHigh = Math.max(0, ...amounts);
  const rough = Math.max(1, (rawHigh - rawLow) / 3);
  const power = 10 ** Math.floor(Math.log10(rough));
  const increment = ([1, 2, 5, 10].find(n => n * power >= rough) ?? 10) * power;
  const low = Math.floor(rawLow / increment) * increment;
  const high = Math.max(low + increment, Math.ceil((rawHigh + increment * .12) / increment) * increment);
  const top = 14, bottom = 121, left = 35, right = width - 10;
  const y = (amount: number) => bottom - (amount - low) / (high - low) * (bottom - top);
  const step = (right - left) / Math.max(1, points.length);
  const x = (index: number) => left + (index + .5) * step;
  const ticks = Array.from({length: Math.round((high - low) / increment) + 1}, (_, n) => low + n * increment);
  const segments = points.flatMap((p, index) => {
    const previous = points[index - 1];
    return index && previous?.amount != null && Number.isFinite(previous.amount) && p.amount != null && Number.isFinite(p.amount)
      ? [{ x1: x(index - 1), y1: y(previous.amount), x2: x(index), y2: y(p.amount) }] : [];
  });
  return <div className="bemobiTrendPanel" ref={panel}>
    <h3>{title} <small>{unit}</small></h3>
    {amounts.length === 0 ? <p className="bemobiCleanNote">Ingen sammenlignbare kvartalstall tilgjengelig.</p> :
    <svg viewBox={`0 0 ${width} 158`} role="img" aria-label={`${title}, ${unit}. ${points.map(p => `${p.period}: ${value(p.amount)}`).join(", ")}`}>
      {ticks.map(tick => <g key={tick}><line className="bemobiChartGrid" x1={left} y1={y(tick)} x2={right} y2={y(tick)} /><text className="bemobiChartAxis" x={left - 5} y={y(tick) + 3} textAnchor="end">{value(tick, 0)}</text></g>)}
      {isMargin && segments.map((line, index) => <line key={index} className="bemobiTrendLine" {...line} />)}
      {points.map((point, index) => {
        const px = x(index), amount = point.amount;
        const valid = amount != null && Number.isFinite(amount);
        const label = /^([1-4])Q(\d{2})$/.exec(point.period);
        const barWidth = Math.min(38, step * .58);
        return <g key={point.period}>
          {!valid ? <text className="bemobiChartAxis" x={px} y={bottom - 5} textAnchor="middle">–</text> : <>
            {isMargin ? <circle className="bemobiChartBar" cx={px} cy={y(amount)} r={3}><title>{`${point.period}: ${value(amount)} ${unit}`}</title></circle> :
              <rect className="bemobiChartBar" x={px - barWidth / 2} y={Math.min(y(amount), y(0))} width={barWidth} height={Math.abs(y(amount) - y(0))} rx={2}><title>{`${point.period}: ${value(amount)} ${unit}`}</title></rect>}
            {step >= 32 && <text className="bemobiChartValue" x={px} y={amount >= 0 ? y(amount) - 5 : Math.min(bottom - 2, y(amount) + 11)} textAnchor="middle">{value(amount, isMargin ? 1 : 0)}</text>}
          </>}
          <text className="bemobiChartAxis" x={px} y={136} textAnchor="middle">{label ? "Q" + label[1] : point.period}</text>
          {label && <text className="bemobiChartYear" x={px} y={150} textAnchor="middle">{label[2]}</text>}
        </g>;
      })}
    </svg>}
  </div>;
}

export default function BemobiPageBase() {
  const [data, setData] = useState<BemobiDashboard | null>(null);
  const [consensus, setConsensus] = useState<BemobiConsensus | null>(null);
  const [failed, setFailed] = useState(false);
  const [consensusFailed, setConsensusFailed] = useState(false);
  const [scenarioYear, setScenarioYear] = useState("auto");
  const [multiple, setMultiple] = useState(14);
  usePageUpdate(data?.market?.price_date ?? data?.latest_result?.published_date, "daily");

  useEffect(() => {
    let active = true;

    const loadDashboard = (initial = false) => {
      const request = initial
        ? fetchPreloadedJson<BemobiDashboard>("/api/bemobi/dashboard")
        : fetch("/api/bemobi/dashboard").then((response) => {
            if (!response.ok) throw new Error("Bemobi dashboard API-feil");
            return response.json() as Promise<BemobiDashboard>;
          });
      request
        .then((result) => {
          if (!active) return;
          setData(result);
          setFailed(false);
        })
        .catch(() => {
          if (!active) return;
          setFailed(true);
        });
    };

    const loadConsensus = (initial = false) => {
      const request = initial
        ? fetchPreloadedJson<BemobiConsensus>("/api/bemobi/consensus")
        : fetch("/api/bemobi/consensus").then((response) => {
            if (!response.ok) throw new Error("Bemobi konsensus API-feil");
            return response.json() as Promise<BemobiConsensus>;
          });
      request
        .then((result) => {
          if (!active) return;
          setConsensus(result);
          setConsensusFailed(false);
        })
        .catch(() => {
          if (!active) return;
          setConsensusFailed(true);
        });
    };

    loadDashboard(true);
    loadConsensus(true);
    const timer = window.setInterval(() => {
      loadDashboard(false);
      loadConsensus(false);
    }, AUTO_REFRESH_MS);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, []);

  if (data == null && !failed) {
    return <LoadingPlaceholder className="loadingPlaceholderPage" label="Laster Bemobi-data" />;
  }

  if (failed && data == null) {
    return (
      <ResourceNotice kind="error">
        <strong>Kunne ikke hente Bemobi-data.</strong>
        <span>Investorvisningen er midlertidig utilgjengelig.</span>
      </ResourceNotice>
    );
  }

  if (!data?.ready) {
    return (
      <div className="bemobiNotice">
        <strong>Bemobi-siden mangler et aktivt datagrunnlag.</strong>
        <span>{data?.reason ?? "Venter på markeds- og resultatdata."}</span>
      </div>
    );
  }

  const market = data.market;
  const result = data.latest_result;
  const resultPeriod = kpiResultPeriod(result);
  const { value: ebitdaMargin, basis: marginBasis } = resolveAdjustedEbitdaMargin(result);
  const valuation = data.valuation;
  const nextReport = data.next_report;
  const quarters = valuation?.source_quarters ?? [];
  const latestQuarter = quarters.at(-1);

  const reportedNetIncomeTtm = completeTtm(quarters, "reported_net_income_parent_mbrl");
  const adjustedEbitdaTtm = completeTtm(quarters, "adjusted_ebitda_mbrl");
  const latestNetDebt = latestQuarter?.reported_net_debt_mbrl;
  const netCashMbrl = typeof latestNetDebt === "number" && Number.isFinite(latestNetDebt)
    ? -latestNetDebt
    : valuation?.ev_anchor_is_current === true ? valuation.net_cash_mbrl ?? null : null;
  const enterpriseValueMbrl = valuation?.market_cap_mbrl == null || netCashMbrl == null
    ? null : valuation.market_cap_mbrl - netCashMbrl;
  const peTtm = positiveRatio(valuation?.market_cap_mbrl, reportedNetIncomeTtm);
  const evEbitdaTtm = positiveRatio(enterpriseValueMbrl, adjustedEbitdaTtm);
  const opFcfYield = adjustedEbitdaTtm == null || completeTtm(quarters, "adjusted_cash_generation_mbrl") == null
    ? null : valuation?.adjusted_fcf_yield_pct ?? null;
  const netCashToMarketCap = valuation?.market_cap_mbrl != null && valuation.market_cap_mbrl > 0 && netCashMbrl != null
    ? netCashMbrl / valuation.market_cap_mbrl * 100 : null;
  const brokerEstimates = consensus?.ready ? consensus.broker_estimates : null;
  const years = estimateYears(brokerEstimates?.years ?? [], market?.price_date);
  const activeYear = scenarioYear === "auto"
    ? (years.length ? String(years[0].year) : "TTM")
    : scenarioYear;
  const activeEstimate = years.find(item => String(item.year) === activeYear);
  const scenarioEps = activeYear === "TTM"
    ? (completeTtm(quarters, "adjusted_net_income_mbrl") == null ? null : valuation?.adjusted_eps_ttm_brl ?? null)
    : positiveRatio(activeEstimate?.net_income_mbrl, data.otello?.bemobi_total_shares == null ? null : data.otello.bemobi_total_shares / 1_000_000);
  const scenario = scenarioValue(scenarioEps, multiple, market?.price_brl);
  const history = historyWindow(valuation?.history_quarters ?? quarters, 8);
  const revenue = (q: ValuationSourceQuarter) => q.harmonized_net_revenue_mbrl ?? null;
  const margin = (q: ValuationSourceQuarter) => {
    const sales = revenue(q);
    return sales != null && sales > 0 && q.adjusted_ebitda_mbrl != null
      ? q.adjusted_ebitda_mbrl / sales * 100 : null;
  };
  const historyMetrics = [
    { title: "Omsetning (harmonisert)", unit: "mill. BRL", read: revenue },
    { title: "Justert EBITDA", unit: "mill. BRL", read: (q: ValuationSourceQuarter) => q.adjusted_ebitda_mbrl ?? null },
    { title: "Beregnet EBITDA-margin", unit: "%", read: margin },
    { title: "Justert nettoresultat", unit: "mill. BRL", read: (q: ValuationSourceQuarter) => q.adjusted_net_income_mbrl ?? null },
  ];
  const valuationRows: { label: string; ttm: number | null | undefined; read: (q: ForwardEstimate) => number | null | undefined; suffix: string }[] = [
    { label: "P/E (rapportert / estimat)", ttm: peTtm, read: q => q.pe, suffix: "x" },
    { label: "EV / EBITDA (justert / estimat)", ttm: evEbitdaTtm, read: q => q.ev_ebitda, suffix: "x" },
    { label: "Resultatavkastning", ttm: peTtm == null ? null : 100 / peTtm, read: q => q.earnings_yield_pct, suffix: " %" },
    { label: "Operasjonell FCF yield", ttm: opFcfYield, read: () => null, suffix: " %" },
    { label: "Nettoresultat (mill. BRL)", ttm: reportedNetIncomeTtm, read: q => q.net_income_mbrl, suffix: "" },
    { label: "EBITDA (mill. BRL)", ttm: adjustedEbitdaTtm, read: q => q.ebitda_mbrl, suffix: "" },
  ];
  const metricLabel = (amount: number | null | undefined, suffix: string) =>
    amount == null || !Number.isFinite(amount) ? "–" : value(amount) + suffix;

  return (
    <div className="bemobiPage bemobiPageClean">
      <section className="card cardPrimary bemobiCleanHero">
        <div>
          <span className="label">BEMOBI</span>
          <h2>Hvordan går Bemobi operasjonelt?</h2>
          <p>Siste resultat, vekst, kontantgenerering og verdsettelse. Se NAV-siden for Otellos verdiandel.</p>
        </div>
        <div className="bemobiHeroStats">
          <div className="bemobiHeroQuote">
            <span>BMOB3</span>
            <strong className="numeric">{market?.price_brl == null ? "–" : `R$ ${value(market.price_brl, 2)}`}</strong>
            <small className="numeric">{dateLabel(market?.price_date)} · {market?.price_source ?? "Kilde ukjent"}</small>
          </div>
          <div className="bemobiHeroQuote">
            <span>Markedsverdi</span>
            <strong className="numeric">{metricLabel(valuation?.market_cap_mbrl, " mill.")}</strong>
            <small>BRL</small>
          </div>
          <div className="bemobiHeroQuote">
            <span>Neste rapport · {nextReport?.period ?? "–"}</span>
            <strong className="numeric">{nextReport?.date ? dateLabel(nextReport.date) : "Ikke bekreftet"}</strong>
            <small>{nextReport?.date && nextReport.date_quality !== "CONFIRMED" ? "Se rapportkalender for status" : "Rapportkalender"}</small>
            {nextReport?.source_url && <a href={nextReport.source_url} target="_blank" rel="noreferrer">Kalender →</a>}
          </div>
        </div>
      </section>

      {failed && (
        <ResourceNotice>
          Ny oppdatering feilet. Siden viser sist vellykket hentede Bemobi-data.
        </ResourceNotice>
      )}

      <section className="bemobiCleanKpiGrid">
        <article className="card cardPrimary bemobiCleanKpi">
          <div className="bemobiCleanKpiHeading">
            <span className="label">Omsetning</span>
            <span className="bemobiCleanKpiQuarter numeric">{resultPeriod}</span>
          </div>
          <strong className="numeric">R$ {value(result?.adjusted_net_revenue_mbrl, 1)}m</strong>
          <small className={`numeric ${metricTone(result?.adjusted_net_revenue_yoy_pct)}`}>{signedPct(result?.adjusted_net_revenue_yoy_pct)} år/år</small>
        </article>
        <article className="card cardPrimary bemobiCleanKpi">
          <div className="bemobiCleanKpiHeading">
            <span className="label">Justert EBITDA</span>
            <span className="bemobiCleanKpiQuarter numeric">{resultPeriod}</span>
          </div>
          <strong className="numeric">R$ {value(result?.adjusted_ebitda_mbrl, 1)}m</strong>
          <small className={`numeric ${metricTone(result?.adjusted_ebitda_yoy_pct)}`}>{signedPct(result?.adjusted_ebitda_yoy_pct)} år/år</small>
        </article>
        <article className="card cardPrimary bemobiCleanKpi">
          <div className="bemobiCleanKpiHeading">
            <span className="label">EBITDA-margin</span>
            <span className="bemobiCleanKpiQuarter numeric">{resultPeriod}</span>
          </div>
          <strong className="numeric">{value(ebitdaMargin, 1)} %</strong>
          <small>{marginBasis === "calculated"
            ? "Beregnet fra EBITDA / omsetning"
            : marginBasis === "reported"
              ? "Rapportert margin"
              : "Ikke tilgjengelig"}</small>
        </article>
        <article className="card cardPrimary bemobiCleanKpi">
          <div className="bemobiCleanKpiHeading">
            <span className="label">Justert resultat</span>
            <span className="bemobiCleanKpiQuarter numeric">{resultPeriod}</span>
          </div>
          <strong className="numeric">R$ {value(result?.adjusted_net_income_mbrl, 1)}m</strong>
          <small className={`numeric ${metricTone(result?.adjusted_net_income_yoy_pct)}`}>{signedPct(result?.adjusted_net_income_yoy_pct)} år/år</small>
        </article>
      </section>

      <section className="bemobiCleanTwinGrid">
        <article className="card cardStandard bemobiCleanSection">
          <div className="cardHeader">
            <div>
              <span className="label">VEKSTDRIVERE</span>
              <h2>Hva driver veksten?</h2>
            </div>
            <span className="pill numeric">{result?.period ?? "SISTE"}</span>
          </div>
          <div className="bemobiDriverGrid">
            <div>
              <span>Payments</span>
              <strong className={`numeric ${metricTone(result?.payments_yoy_pct)}`}>{signedPct(result?.payments_yoy_pct, 0)}</strong>
              <small>år/år</small>
            </div>
            <div>
              <span>SaaS</span>
              <strong className={`numeric ${metricTone(result?.saas_yoy_pct)}`}>{signedPct(result?.saas_yoy_pct, 0)}</strong>
              <small>år/år</small>
            </div>
          </div>
          <p className="bemobiCleanNote">
            Samlet rapportert omsetningsvekst i kvartalet: <strong className="numeric">{signedPct(result?.adjusted_net_revenue_yoy_pct)}</strong>.
          </p>
        </article>

        <article className="card cardStandard bemobiCleanSection">
          <div className="cardHeader">
            <div>
              <span className="label">KONTANTGENERERING</span>
              <h2>Hvor mye blir til cash?</h2>
            </div>
          </div>
          <div className="bemobiCashMetricGrid">
            <div>
              <span>EBITDA − capex</span>
              <strong className="numeric">R$ {value(result?.ebitda_less_capex_mbrl, 1)}m</strong>
              <small>siste kvartal</small>
            </div>
            <div>
              <span>Cash conversion</span>
              <strong className="numeric">{value(result?.cash_conversion_pct, 1)} %</strong>
              <small>rapportert av Bemobi</small>
            </div>
            <div>
              <span>Netto cash</span>
              <strong className="numeric">R$ {value(netCashMbrl, 1)}m</strong>
              <small className="numeric">{netCashMbrl == null ? "Mangler gyldig kvartalstall" : latestQuarter?.period ?? valuation?.ev_anchor_period ?? "–"} · {metricLabel(netCashToMarketCap, " %")} av markedsverdi</small>
            </div>
          </div>
        </article>
      </section>

      <BemobiResultSurprise comparison={consensus?.ready ? consensus.result_surprise : undefined} period={result?.period} failed={consensusFailed} />

      <section className="bemobiCleanTwinGrid">
        <article className="card cardStandard bemobiCleanValuation">
          <div className="cardHeader">
            <div><span className="label">VERDSETTELSE</span><h2>Hva betaler markedet?</h2></div>
          </div>
          <div className="bemobiAnalysisTableWrap">
            <table className="bemobiAnalysisTable">
              <thead><tr><th scope="col">Nøkkeltall</th><th scope="col">TTM</th>{years.map(item => <th scope="col" key={item.year}>{item.year}E</th>)}</tr></thead>
              <tbody>{valuationRows.map(row => <tr key={row.label}><th scope="row">{row.label}</th><td className="numeric">{metricLabel(row.ttm, row.suffix)}</td>{years.map(item => <td className="numeric" key={item.year}>{metricLabel(row.read(item), row.suffix)}</td>)}</tr>)}</tbody>
            </table>
          </div>
          <div className="bemobiValuationSources">
            <span>{valuation?.period ?? "TTM"} · P/E TTM bruker rapportert resultat til morselskapets eiere. EBITDA TTM er justert. Estimatkolonner følger meglerens resultatdefinisjoner.</span>
            <span>FCF yield: EBITDA minus capex, ikke IFRS-fri kontantstrøm. Resultatavkastning er ikke utbytteavkastning.</span>
            {brokerEstimates?.source_url && years.length > 0 && <a href={brokerEstimates.source_url} target="_blank" rel="noreferrer">{brokerEstimates.source ?? "Meglergrunnlag"} · {dateLabel(brokerEstimates.published_date)} →</a>}
            {consensusFailed && <span>Estimatkilden kunne ikke oppdateres. Eventuelle estimater er fra siste vellykkede innhenting.</span>}
            {years.length === 0 && <span>Ingen aktuelle årsestimater tilgjengelig.</span>}
          </div>
        </article>
        <article className="card cardStandard bemobiCleanValuation">
          <div className="cardHeader"><div><span className="label">SCENARIO</span><h2>Multipelsensitivitet</h2></div><span className="pill">ikke kursmål</span></div>
          <div className="bemobiScenarioControls">
            <label>Resultatgrunnlag <select value={scenarioYear} onChange={event => setScenarioYear(event.target.value)}>
              <option value="auto">Automatisk ({years.length ? years[0].year + "E" : "TTM"})</option>
              <option value="TTM">TTM (justert EPS)</option>
              {scenarioYear !== "auto" && scenarioYear !== "TTM" && !activeEstimate && <option value={scenarioYear}>{scenarioYear}E (ikke tilgjengelig)</option>}
              {years.map(item => <option key={item.year} value={String(item.year)}>{item.year}E (meglerestimat)</option>)}
            </select></label>
            <label>P/E-multippel <strong className="numeric">{multiple}x</strong><input type="range" min={6} max={25} step={1} value={multiple} onChange={event => setMultiple(Number(event.target.value))} /></label>
          </div>
          <p className="bemobiCleanNote">EPS: {scenarioEps == null ? "–" : `${value(scenarioEps, 2)} BRL`} · {activeYear === "TTM" ? "Justert TTM" : activeYear + "E"} · BMOB3 {metricLabel(market?.price_brl, " BRL")}</p>
          <div className="bemobiCleanScenarioGrid bemobiScenarioResults">
            <div><span>Implisitt aksjekurs</span><strong className="numeric">{scenario == null ? "–" : `R$ ${value(scenario.price, 2)}`}</strong></div>
            <div><span>Endring fra BMOB3</span><strong className={`numeric ${metricTone(scenario?.changePct)}`}>{signedPct(scenario?.changePct)}</strong></div>
          </div>
          {scenario == null && <p className="bemobiCleanNote">Mangler gyldig EPS eller aksjekurs for valgt periode. Ingen automatisk overgang til annet resultatgrunnlag.</p>}
          <p className="bemobiCleanNote">Beregning: EPS × valgt P/E. For årsestimater beregnes EPS fra meglerens nettoresultat og antall aksjer i dashboardet. Ekskluderer utdelinger. TTM-scenarioet bruker justert EPS, mens P/E TTM i tabellen bruker rapportert resultat.</p>
        </article>
      </section>

      <BemobiValuationHistory history={valuation?.historical_valuation} />
      <BemobiCapitalAllocation data={data.capital_allocation} netCash={netCashMbrl} netCashPeriod={latestQuarter?.period} />

      <MobileDetails title="Kvartalsgrafer, tabell og kilder">
        <section className="card cardStandard bemobiCleanHistory">
          <div className="cardHeader">
            <div>
              <span className="label">KVARTALSUTVIKLING</span>
              <h2>Kvartalsutvikling</h2>
            </div>
          </div>
          <div className="bemobiTrendGrid">
            {historyMetrics.map(metric => <QuarterChart key={metric.title} title={metric.title} unit={metric.unit} points={history.map(item => ({ period: item.period, amount: item.fact ? metric.read(item.fact) : null }))} />)}
          </div>
          <p className="bemobiCleanNote">Inntil åtte kvartaler. Manglende kildebelagte verdier vises som hull; margin beregnes kun fra harmonisert omsetning og justert EBITDA.</p>
          <details className="bemobiHistoryDetails">
            <summary>Vis kvartalstabell og kilder</summary>
          <div className="bemobiQuarterTableWrap">
            <table className="bemobiQuarterTable">
              <thead>
                <tr>
                  <th>Kvartal</th>
                  <th>Omsetning</th>
                  <th>Justert EBITDA</th>
                  <th>Margin</th>
                  <th>Justert resultat</th>
                </tr>
              </thead>
              <tbody>
                {history.map(({ period, fact: quarter }) => {
                  const sales = quarter ? revenue(quarter) : null;
                  const ebitda = quarter?.adjusted_ebitda_mbrl ?? null;
                  const marginPct = quarter ? margin(quarter) : null;
                  return (
                    <tr key={period}>
                      <td data-label="Kvartal"><strong className="numeric">{period}</strong>{quarter?.source_url && <> · <a href={quarter.source_url} target="_blank" rel="noreferrer">Kilde</a></>}</td>
                      <td className="numeric" data-label="Omsetning">{metricLabel(sales, "m")}</td>
                      <td className="numeric" data-label="Justert EBITDA">{metricLabel(ebitda, "m")}</td>
                      <td className="numeric" data-label="Margin">{metricLabel(marginPct, " %")}</td>
                      <td className="numeric" data-label="Justert resultat">{metricLabel(quarter?.adjusted_net_income_mbrl, "m")}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          </details>
          <div className="bemobiCleanFooterMeta">
            <span className="numeric">Siste rapport: {result?.period ?? "–"} · publisert {dateLabel(result?.published_date)}</span>
            {result?.source_url && (
              <a href={result.source_url} target="_blank" rel="noreferrer">Åpne resultatkilden →</a>
            )}
            {nextReport?.source_url && (
              <a href={nextReport.source_url} target="_blank" rel="noreferrer">Bemobi-kalender →</a>
            )}
          </div>
        </section>
      </MobileDetails>
    </div>
  );
}
