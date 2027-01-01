import MobileDetails from "./MobileDetails";
import { useEffect, useState, type ReactNode } from "react";
import { fetchPreloadedJson } from "./navigationDataPreload";
import LoadingPlaceholder from "./LoadingPlaceholder";
import ResourceNotice from "./ResourceNotice";
import ConsensusHistoryPanel, { type ConsensusHistoryLink } from "./ConsensusHistoryPanel";
import { usePageUpdate } from "./pageUpdateStatus";
import { buildNextQuarterConsensus, MAIN_QUARTER_METRICS, type NextQuarterEstimate, type QuarterColumn } from "./nextQuarterConsensus";
import { compareQuarterMetric, type ReportedQuarter } from "./quarterComparison";
import "./consensus-page.css";
import { navAtTarget, annualGrowth } from "./consensusValuation";
import { estimateYears } from "./bemobiAnalysisMetrics";
import { osloCalendarYear } from "./uiFormat";
import AnalystUpdates from "./AnalystUpdates";
import ResearchDiscovery, { type ResearchDiscoveryState } from "./ResearchDiscovery";
import ReviewedBrokerModels, { type ReviewedBrokerModel } from "./ReviewedBrokerModels";
import QuarterInsightPanel, { type QuarterSnapshot } from "./QuarterInsightPanel";

type Analyst = {
  institution: string;
  analyst: string;
  rating: "BUY" | "HOLD" | "SELL" | string;
  target_price_brl: number;
  last_update: string;
};

type BrokerYear = {
  year: number;
  revenue_mbrl?: number | null;
  ebitda_mbrl?: number | null;
  ebit_mbrl?: number | null;
  net_income_mbrl?: number | null;
  eps_brl?: number | null;
  net_debt_mbrl?: number | null;
  market_cap_mbrl?: number | null;
  enterprise_value_mbrl?: number | null;
  pe?: number | null;
  earnings_yield_pct?: number | null;
  ev_ebitda?: number | null;
  ev_ebit?: number | null;
};

type BeatMissMetric = {
  metric: string;
  label: string;
  estimate: number;
  actual: number;
  beat_miss_pct?: number | null;
};

type BeatMissPeriod = {
  period: string;
  broker: string;
  published_date: string;
  source_url: string;
  metrics: BeatMissMetric[];
};

type ConsensusPayload = {
  ready: boolean;
  reason?: string;
  as_of_date?: string | null;
  market?: {
    price_brl?: number | null;
    price_date?: string | null;
    price_source?: string | null;
  };
  research_discovery?: ResearchDiscoveryState[];
  reviewed_broker_models?: ReviewedBrokerModel[];
  nav_sensitivity?: { bemobi_value_per_otello_share_nok?: number | null; brl_nok?: number | null; brl_nok_date?: string | null };
  coverage?: {
    analyst_count?: number | null;
    buy_count?: number | null;
    hold_count?: number | null;
    sell_count?: number | null;
    buy_pct?: number | null;
    average_target_brl?: number | null;
    high_target_brl?: number | null;
    low_target_brl?: number | null;
    upside_to_average_pct?: number | null;
    source?: string | null;
    source_url?: string | null;
    checked_date?: string | null;
  };
  analysts?: Analyst[];
  broker_estimates?: {
    source?: string | null;
    source_url?: string | null;
    published_date?: string | null;
    quality?: string | null;
    broker_count?: number | null;
    year_range?: string | null;
    years?: BrokerYear[];
    note?: string | null;
  };
  next_quarter?: {
    period?: string | null;
    status?: string | null;
    estimates?: NextQuarterEstimate[];
    tracked_metrics?: string[];
    estimate_history?: QuarterSnapshot[];
    note?: string | null;
  };
  beat_miss?: BeatMissPeriod[];
  quarter_comparison?: {
    latest_report?: ReportedQuarter | null;
    prior_year?: ReportedQuarter | null;
  };
  history_link?: ConsensusHistoryLink;
  sources?: Array<{ label: string; source: string; url?: string | null }>;
};

const AUTO_REFRESH_MS = 5 * 60 * 1000;

function finite(input: number | null | undefined): input is number {
  return input != null && Number.isFinite(input);
}

function value(input: number | null | undefined, digits = 1) {
  if (!finite(input)) return "–";
  return input.toLocaleString("nb-NO", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function signedPct(input: number | null | undefined, digits = 1) {
  if (!finite(input)) return "–";
  const prefix = input > 0 ? "+" : input < 0 ? "−" : "";
  return `${prefix}${value(Math.abs(input), digits)} %`;
}

function dateLabel(input?: string | null) {
  if (!input) return "–";
  const [year, month, day] = input.split("-");
  return year && month && day ? `${day}.${month}.${year}` : input;
}

function compactDateLabel(input: string) {
  const [year, month, day] = input.split("-");
  return year && month && day ? `${day}.${month}.${year.slice(-2)}` : input;
}

function ratingLabel(input?: string | null) {
  if (input === "BUY") return "Kjøp";
  if (input === "HOLD") return "Hold";
  if (input === "SELL") return "Selg";
  return input ?? "–";
}

function tone(input: number | null | undefined) {
  if (!finite(input) || input === 0) return "neutral";
  return input > 0 ? "positive" : "negative";
}

function SourceLink({ url, children }: { url?: string | null; children: ReactNode }) {
  if (!url) return <span>{children}</span>;
  return <a href={url} target="_blank" rel="noreferrer">{children}</a>;
}

function quarterChangeLabel(change: number | null, isPercent: boolean) {
  if (!finite(change)) return "–";
  if (!isPercent) return signedPct(change);
  const prefix = change > 0 ? "+" : change < 0 ? "−" : "";
  return `${prefix}${value(Math.abs(change), 1)} pp.`;
}

function forwardMetricValue(metric: string, year: BrokerYear) {
  if (metric === "revenue") return finite(year.revenue_mbrl) ? `R$ ${value(year.revenue_mbrl, 0)}m` : "–";
  if (metric === "ebitda") return finite(year.ebitda_mbrl) ? `R$ ${value(year.ebitda_mbrl, 1)}m` : "–";
  if (metric === "margin") {
    return finite(year.ebitda_mbrl) && finite(year.revenue_mbrl) && year.revenue_mbrl !== 0
      ? `${value(year.ebitda_mbrl / year.revenue_mbrl * 100, 1)} %`
      : "–";
  }
  if (metric === "net_income") return finite(year.net_income_mbrl) ? `R$ ${value(year.net_income_mbrl, 1)}m` : "–";
  if (metric === "eps") return finite(year.eps_brl) ? `R$ ${value(year.eps_brl, 2)}` : "–";
  if (metric === "pe") return finite(year.pe) ? `${value(year.pe, 1)}x` : "–";
  if (metric === "earnings_yield") return finite(year.earnings_yield_pct) ? `${value(year.earnings_yield_pct, 1)} %` : "–";
  if (metric === "ev_ebitda") return finite(year.ev_ebitda) ? `${value(year.ev_ebitda, 1)}x` : "–";
  return "–";
}

function QuarterBrokerTable({
  preview, columns,
}: {
  preview: ReturnType<typeof buildNextQuarterConsensus>;
  columns: QuarterColumn[];
}) {
  const format = (input: number | null | undefined, column: QuarterColumn) =>
    finite(input) ? `${value(input, 1)}${column.unit === "pct" ? " %" : ""}` : "–";
  return (
    <div className="consensusTableWrap consensusNextTableWrap">
      <table id="quarter-expectations-table" className="consensusTable consensusNextTable consensusBrokerTable">
        <thead>
          <tr>
            <th scope="col">Måltall<small>Beløp i R$ mill.</small></th>
            {preview.brokers.map((broker) => (
              <th
                scope="col"
                key={broker.broker}
                title={broker.sourceEvidence === "OFFICIAL_BROKER_ARTICLE_VERIFIED"
                  ? "Offentlig artikkel. Kontrollert dato er ikke publiseringsdato."
                  : broker.sourceEvidence === "BROKER_PUBLISHED_SUMMARY"
                    ? "Offentlig sammendrag fra meglerhuset."
                    : undefined}
              >
                <span className="consensusBrokerName"><SourceLink url={broker.sourceUrls[0]}>{broker.broker}</SourceLink></span>
                <small className="consensusBrokerDate">{broker.publishedDate
                  ? dateLabel(broker.publishedDate)
                  : broker.verifiedDate
                    ? `Sjekket ${compactDateLabel(broker.verifiedDate)}`
                    : "Dato ukjent"}</small>
                {broker.sourceUrls.slice(1).map((url, index) => <small key={url}><SourceLink url={url}>Kilde {index + 2}</SourceLink></small>)}
              </th>
            ))}
            <th scope="col" className="consensusAverageCell">Snitt</th>
          </tr>
        </thead>
        <tbody>
          {columns.map((column) => (
            <tr key={column.key}>
              <th scope="row">{column.label}</th>
              {preview.brokers.map((broker) => {
                const cell = broker.values[column.key];
                return <td className="numeric" key={broker.broker} title={cell?.derived ? cell.derivation || "Beregnet fra dette meglerhusets publiserte tall" : undefined}>
                   <span className="consensusMobileBrokerLabel">
                     <SourceLink url={broker.sourceUrls[0]}>{broker.broker}</SourceLink>
                     <small>{broker.publishedDate ? dateLabel(broker.publishedDate) : broker.verifiedDate ? `Sjekket ${compactDateLabel(broker.verifiedDate)}` : "Dato ukjent"}</small>
                   </span>
                   <span className="consensusBrokerValue">{format(cell?.value, column)}{cell?.derived ? " *" : ""}</span>
                 </td>;
              })}
              <td className="numeric consensusAverageCell">
                <strong>{format(preview.averages[column.key]?.value, column)}</strong>
                {preview.averages[column.key]?.count ? <small className="consensusAverageCount">n = {preview.averages[column.key].count}</small> : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function ConsensusPage() {
  const [data, setData] = useState<ConsensusPayload | null>(null);
  const [failed, setFailed] = useState(false);
  const [showAllQuarterMetrics, setShowAllQuarterMetrics] = useState(false);
  const [showAllComparisonMetrics, setShowAllComparisonMetrics] = useState(false);
  usePageUpdate(data?.as_of_date, "daily");

  useEffect(() => {
    let active = true;
    const load = (initial = false) => {
      const request = initial
        ? fetchPreloadedJson<ConsensusPayload>("/api/bemobi/consensus")
        : fetch("/api/bemobi/consensus").then((response) => {
            if (!response.ok) throw new Error("Konsensus API-feil");
            return response.json() as Promise<ConsensusPayload>;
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

    load(true);
    const timer = window.setInterval(load, AUTO_REFRESH_MS);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, []);

  if (data == null && !failed) return <LoadingPlaceholder className="loadingPlaceholderPage" label="Laster konsensusdata" />;
  if (failed && data == null) return <ResourceNotice kind="error">Kunne ikke hente konsensusdata.</ResourceNotice>;
  if (!data?.ready) return <div className="consensusNotice"><strong>Konsensus er ikke klar.</strong><span>{data?.reason}</span></div>;

  const coverage = data.coverage;
  const market = data.market;
  const broker = data.broker_estimates;
  const currentYear = osloCalendarYear();
  const allBrokerYears = broker?.years ?? [];
  const brokerYears = estimateYears(allBrokerYears, currentYear);
  const nextQuarter = data.next_quarter;
  const nextQuarterEstimates = nextQuarter?.estimates ?? [];
  const previewMatrix = buildNextQuarterConsensus(nextQuarterEstimates);
  const primaryPreviewColumns = previewMatrix.columns.filter((column) => MAIN_QUARTER_METRICS.includes(column.metric));
  const hasPublicPreview = nextQuarter?.status === "PUBLIC_ESTIMATES_AVAILABLE" && previewMatrix.brokers.length > 0;
  const previewBrokers = [...new Set(nextQuarterEstimates.map((estimate) => estimate.broker ?? "Meglerhus"))];
  const previewBroker = previewBrokers.join(" / ");
  const previewSources = previewBrokers.map((broker) => nextQuarterEstimates.find((estimate) => (estimate.broker ?? "Meglerhus") === broker)!);
  const analysts = data.analysts ?? [];
  const beatMiss = data.beat_miss ?? [];
  const latestReport = data.quarter_comparison?.latest_report;
  const priorYearReport = data.quarter_comparison?.prior_year;
  const comparisonReports = [latestReport, priorYearReport].filter((report): report is ReportedQuarter => report != null);
  const quarterComparisonEstimates = previewMatrix.columns.flatMap<NextQuarterEstimate & { brokerCount: number }>((column) => {
    const average = previewMatrix.averages[column.key];
    if (!average || average.value == null) return [];
    return [{
      metric: column.metric,
      label: column.label,
      ...(column.unit === "mbrl" ? { value_mbrl: average.value } : { value_pct: average.value }),
      brokerCount: average.count,
    }];
  });
  const targetLow = coverage?.low_target_brl;
  const targetHigh = coverage?.high_target_brl;
  const targetAverage = coverage?.average_target_brl;
  const marketPrice = market?.price_brl;
  const targetRangeReady = finite(targetLow) && finite(targetHigh) && targetHigh > targetLow;
  const rangePosition = (input?: number | null) => {
    if (!targetRangeReady || !finite(input)) return null;
    const low = finite(marketPrice) ? Math.min(targetLow, marketPrice) : targetLow;
    const high = finite(marketPrice) ? Math.max(targetHigh, marketPrice) : targetHigh;
    return (input - low) / (high - low) * 100;
  };

  const targetContribution = navAtTarget(marketPrice, targetAverage, data.nav_sensitivity?.bemobi_value_per_otello_share_nok);
  const forwardRows = [
    ["revenue", "Omsetning"],
    ["ebitda", "EBITDA"],
    ["margin", "EBITDA-margin"],
    ["net_income", "Resultat"],
    ["eps", "EPS"],
    ["pe", "P/E"],
    ["earnings_yield", "Resultatavkastning"],
    ["ev_ebitda", "EV/EBITDA"],
  ] as const;

  return (
    <div className="consensusPage consensusPageV2">
      <section className="card cardPrimary consensusHero consensusHeroV2">
        <div>
          <span className="label">BEMOBI / KONSENSUS</span>
          <h2>Hva forventer markedet?</h2>
          <p>Kursmål, neste kvartals forventninger, historisk beat/miss og hvordan meglerestimater endres etter resultat.</p>
        </div>
        <div className="consensusHeroPrice">
          <span>BMOB3</span>
          <strong className="numeric">R$ {value(marketPrice, 2)}</strong>
          <small className="numeric">{dateLabel(market?.price_date)} · {market?.price_source ?? "marked"}</small>
        </div>
      </section>

      <QuarterInsightPanel
        period={nextQuarter?.period}
        preview={hasPublicPreview ? previewMatrix : buildNextQuarterConsensus([])}
        priorYear={priorYearReport}
        snapshots={nextQuarter?.estimate_history ?? []}
        beatMiss={beatMiss}
      />

      <section className="consensusKpis consensusKpisV2">
        <article className="card cardPrimary">
          <span className="label">Konsensusmål</span>
          <strong className="numeric">R$ {value(targetAverage, 2)}</strong>
          <small className={`numeric ${tone(coverage?.upside_to_average_pct)}`}>{signedPct(coverage?.upside_to_average_pct)} mot dagens kurs</small>
        </article>
        <article className="card cardPrimary">
          <span className="label">Kjøpsandel</span>
          <strong className="numeric">{value(coverage?.buy_pct, 0)} %</strong>
          <small className="numeric">{coverage?.buy_count ?? 0} kjøp · {coverage?.hold_count ?? 0} hold · {coverage?.sell_count ?? 0} selg</small>
        </article>
        <article className="card cardPrimary">
          <span className="label">Neste rapport</span>
          <strong className="numeric">{nextQuarter?.period ?? "–"}</strong>
          <small>{hasPublicPreview ? `${previewBroker}-preview tilgjengelig` : "Venter på offentlig preview"}</small>
        </article>
      </section>

      <div className={`consensusQuarterCards${hasPublicPreview ? " hasComparison" : ""}`}>
        <section className="card cardStandard consensusNextReport">
          <div className="cardHeader">
            <div><span className="label">NESTE RAPPORT</span><h2 className="numeric">{nextQuarter?.period ?? "Neste kvartal"} forventninger</h2></div>
            <span className={`pill${hasPublicPreview ? "" : " muted"}`}>{hasPublicPreview ? `${previewBrokers.length} MEGLERHUS` : "VENTER"}</span>
          </div>
          {hasPublicPreview ? (
            <>
              <QuarterBrokerTable preview={previewMatrix} columns={showAllQuarterMetrics ? previewMatrix.columns : primaryPreviewColumns} />
              {previewMatrix.columns.length > primaryPreviewColumns.length && (
                <button type="button" className="consensusMetricToggle" aria-expanded={showAllQuarterMetrics} aria-controls="quarter-expectations-table" onClick={() => setShowAllQuarterMetrics((current) => !current)}>
                  {showAllQuarterMetrics ? "Vis færre måltall" : "Vis flere måltall"}
                </button>
              )}
              <p className="consensusNote">Klikk på meglernavnet for kilden. Snittet vekter meglerhus likt (n = antall). * = beregnet verdi. Ordinært og justert nettoresultat holdes adskilt.</p>
            </>
          ) : (
            <div className="cardSecondary consensusWaitingPreview">
              <strong>Ingen verifisert offentlig preview ennå.</strong>
              <p>{nextQuarter?.note ?? "Estimatene fylles inn når de kan verifiseres mot en offentlig meglerkilde."}</p>
              <div className="trackedMetrics">{(nextQuarter?.tracked_metrics ?? []).map((metric) => <span key={metric}>{metric}</span>)}</div>
            </div>
          )}
        </section>

        {hasPublicPreview && (
          <section className="card cardStandard consensusComparisonCard">
            <div className="cardHeader">
              <div><span className="label">SISTE RAPPORT</span><h2>Sammenligning med siste rapport</h2></div>
            </div>
            <div className="consensusTableWrap consensusNextTableWrap">
              <table id="quarter-comparison-table" className="consensusTable consensusComparisonTable">
                <thead>
                  <tr><th>Måltall</th><th>{nextQuarter?.period ?? "Neste kvartal"} snitt</th><th>{latestReport?.period ?? "Siste rapport"}</th><th>{priorYearReport?.period ?? "Samme kvartal i fjor"}</th><th>Beat-grense</th></tr>
                </thead>
                <tbody>
                  {quarterComparisonEstimates.map((estimate) => {
                    if (!showAllComparisonMetrics && !MAIN_QUARTER_METRICS.includes(estimate.metric)) return null;
                    const isAmount = finite(estimate.value_mbrl);
                    const hasBeatThreshold = (isAmount && estimate.metric !== "capex_mbrl") || estimate.metric === "ebitda_margin_pct";
                    const formattedEstimate = isAmount ? `R$ ${value(estimate.value_mbrl, 1)}m` : `${value(estimate.value_pct, 1)} %`;
                    return (
                      <tr key={`${estimate.metric}:${isAmount ? "mbrl" : "pct"}`}>
                        <td><strong>{estimate.label}</strong></td>
                        <td className="numeric" data-label={`${nextQuarter?.period ?? "Neste kvartal"} snitt`}>{formattedEstimate}<small className="consensusAverageCount">n = {estimate.brokerCount}</small></td>
                        {[latestReport, priorYearReport].map((report, index) => {
                          const comparison = compareQuarterMetric(estimate, report);
                          return <td className="numeric" key={index} data-label={report?.period ?? (index === 0 ? "Siste rapport" : "Samme kvartal i fjor")}>
                            {finite(comparison.actual) ? isAmount ? `R$ ${value(comparison.actual, 1)}m` : `${value(comparison.actual, 1)} %` : "–"}
                            <small className={tone(comparison.change)}>{quarterChangeLabel(comparison.change, comparison.isPercent)}</small>
                          </td>;
                        })}
                        <td className="numeric" data-label="Beat-grense">{hasBeatThreshold ? `> ${formattedEstimate}` : "–"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            {previewMatrix.columns.length > primaryPreviewColumns.length && (
              <button type="button" className="consensusMetricToggle" aria-expanded={showAllComparisonMetrics} aria-controls="quarter-comparison-table" onClick={() => setShowAllComparisonMetrics((current) => !current)}>
                {showAllComparisonMetrics ? "Vis færre måltall" : "Vis flere måltall"}
              </button>
            )}
            <div className="consensusPreviewMeta">
              <span>Endring under rapporttallene viser estimatet mot perioden. Prosentpoeng (pp.) for marginer; prosent for beløp. Beregnet fra viste, avrundede tall.</span>
              <span>Snittet gir lik vekt til hvert meglerhus. n viser antall bidrag per måltall; manglende tall utelates. Ordinært og justert nettoresultat holdes adskilt.</span>
              <span>Beat = faktisk resultat over snittet av sammenlignbare meglerestimater.</span>
              {comparisonReports.map((report) => (
                <SourceLink key={report.period} url={report.source_url}>Rapporttall {report.period}: {report.source_name}{report.source_page ? ` · side ${report.source_page}` : ""} →</SourceLink>
              ))}
              {previewSources.map((estimate) => (
                <SourceLink key={estimate.broker ?? "broker"} url={estimate.source_url}>Kilde: {estimate.broker}{estimate.published_date ? ` · ${dateLabel(estimate.published_date)}` : ""} →</SourceLink>
              ))}
            </div>
          </section>
        )}
      </div>

      <MobileDetails title="Estimater og meglermodeller">
        <section className="card cardStandard consensusForward consensusForwardV2">
          <div className="cardHeader">
            <div><span className="label">FORWARD ESTIMATER</span><h2>{broker?.source ?? "Meglerestimat"}</h2></div>
            <SourceLink url={broker?.source_url}><span className="pill numeric">{broker?.published_date ? dateLabel(broker.published_date) : "KILDE"}</span></SourceLink>
          </div>
          <p className="consensusNote">Kildeverifisert årsmodell fra ett meglerhus, ikke markedskonsensus. Vekst er beregnet fra sammenhengende prognoseår. Multipler bruker vist BMOB3-kurs. Manglende gjelds- eller kontantstrømsestimater er ikke erstattet med antakelser.</p>
          {brokerYears.length === 0 && <p className="consensusNote">Ingen aktuelle årsestimater tilgjengelig.</p>}
          {brokerYears.length > 0 && (
            <>
              <div className="consensusTableWrap consensusForwardMatrixWrap">
                <table className="consensusTable consensusForwardMatrix">
                  <thead><tr><th>Måltall</th>{brokerYears.map((year) => <th key={year.year}>{year.year}E</th>)}</tr></thead>
                  <tbody>
                    {forwardRows.map(([metric, label]) => (
                      <tr key={metric}>
                        <td><strong>{label}</strong></td>
                        {brokerYears.map((year) => {
                          const field = metric === "revenue" ? "revenue_mbrl" : metric === "ebitda" ? "ebitda_mbrl" : metric === "net_income" ? "net_income_mbrl" : null;
                          const previous = allBrokerYears.find((item) => item.year === year.year - 1);
                          const growth = field && previous ? annualGrowth(previous[field], year[field]) : null;
                          return <td key={`${metric}-${year.year}`}>{forwardMetricValue(metric, year)}{growth != null && <small className={`consensusAnnualGrowth ${tone(growth)}`}>{signedPct(growth)} år/år</small>}</td>;
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="consensusNetCashRow">
                {brokerYears.map((year) => (
                  <span className="numeric" key={year.year}>{year.year}E: {finite(year.net_debt_mbrl) ? (year.net_debt_mbrl <= 0 ? `netto kontanter R$ ${value(Math.abs(year.net_debt_mbrl), 0)}m` : `netto gjeld R$ ${value(year.net_debt_mbrl, 0)}m`) : "netto gjeld/kontanter –"}</span>
                ))}
              </div>
            </>
          )}
          {broker?.note && <p className="consensusNote">{broker.note}</p>}
        </section>

        <ReviewedBrokerModels models={data.reviewed_broker_models ?? []} currentYear={currentYear} />
      </MobileDetails>

      <ConsensusHistoryPanel history={data.history_link} />

      <section className="card cardStandard consensusTargetRange">
        <div className="cardHeader">
          <div><span className="label">KURSMÅL</span><h2>Analytikernes spenn</h2></div>
          <SourceLink url={coverage?.source_url}><span className="pill numeric">{coverage?.analyst_count ?? 0} ANALYTIKERE</span></SourceLink>
        </div>
        {targetRangeReady ? (
          <div className="targetRangeVisual">
            <div className="targetRangeNumbers"><span className="numeric">Lav R$ {value(targetLow, 2)}</span><span className="numeric">Snitt R$ {value(targetAverage, 2)}</span><span className="numeric">Høy R$ {value(targetHigh, 2)}</span></div>
            <div className="targetRangeTrack">
              <span className="consensusTargetBand" style={{ left: `${rangePosition(targetLow)}%`, width: `${(rangePosition(targetHigh) ?? 100) - (rangePosition(targetLow) ?? 0)}%` }} />
              {rangePosition(targetAverage) != null && <i className="targetRangeAverage" style={{ left: `${rangePosition(targetAverage)}%` }} />}
              {rangePosition(marketPrice) != null && <i className="targetRangeMarket" style={{ left: `${rangePosition(marketPrice)}%` }} />}
            </div>
            <div className="targetRangeLegend"><span><i className="averageDot" />Konsensusmål</span><span className="numeric"><i className="marketDot" />BMOB3 R$ {value(marketPrice, 2)}</span></div>
          </div>
        ) : <div className="consensusEmptyInline">Kursmålsspenn mangler.</div>}
        <div className="quarterInsightKpis consensusNavEffect">
          <div><span>Oppside mot BMOB3</span><strong className={tone(coverage?.upside_to_average_pct)}>{signedPct(coverage?.upside_to_average_pct)}</strong></div>
          <div><span>Bemobi-verdi per OTEC-aksje ved snittmål</span><strong className="numeric">{value(targetContribution?.contribution, 2)} kr</strong></div>
          <div><span>Isolert endring i NAV per OTEC-aksje</span><strong className={tone(targetContribution?.delta)}>{finite(targetContribution?.delta) && targetContribution.delta > 0 ? "+" : ""}{value(targetContribution?.delta, 2)} kr</strong></div>
        </div>
        <p className="consensusNote">Scenario, ikke prognose: kun Bemobi-kurs endres. Eierandel, øvrige eiendeler, OTEC-aksjeantall og BRL/NOK ({value(data.nav_sensitivity?.brl_nok, 4)}, {dateLabel(data.nav_sensitivity?.brl_nok_date)}) holdes uendret. Kursmål kan være fra ulike datoer.</p>
      </section>

      <AnalystUpdates analysts={analysts} coverageUrl={coverage?.source_url} estimates={nextQuarterEstimates} history={data.history_link} />
      <ResearchDiscovery states={data.research_discovery ?? []} />

      <section className="consensusDetailsStack">
        <details className="card cardStandard consensusDisclosure">
          <summary><span><span className="label">DETALJER</span><h2>Analytikere og kursmål</h2></span><b>Vis</b></summary>
          <div className="consensusTableWrap">
            <table className="consensusTable analystTable">
              <thead><tr><th>Meglerhus</th><th>Analytiker</th><th>Anbefaling</th><th>Kursmål</th><th>Oppdatert</th></tr></thead>
              <tbody>
                {analysts.map((analyst) => (
                  <tr key={analyst.institution}>
                    <td><strong>{analyst.institution}</strong></td>
                    <td>{analyst.analyst}</td>
                    <td><span className={`rating ${analyst.rating.toLowerCase()}`}>{ratingLabel(analyst.rating)}</span></td>
                    <td className="numeric">R$ {value(analyst.target_price_brl, 2)}</td>
                    <td className="numeric">{dateLabel(analyst.last_update)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>

        <details className="card cardStandard consensusDisclosure">
          <summary><span><span className="label">DETALJER</span><h2>Beat/miss per kvartal</h2></span><b>Vis</b></summary>
          <div className="beatMissGrid beatMissGridDetails">
            {beatMiss.map((period) => (
              <article key={period.period}>
                <div className="beatMissHeader"><div><strong className="numeric">{period.period}</strong><span>{period.broker}</span></div><SourceLink url={period.source_url}><span>Kilde →</span></SourceLink></div>
                {period.metrics.map((metric) => (
                  <div className="beatMissRow" key={`${period.period}-${metric.metric}`}>
                    <span>{metric.label}</span>
                    <div><small className="numeric">Est. R$ {value(metric.estimate, 1)}m</small><small className="numeric">Faktisk R$ {value(metric.actual, 1)}m</small></div>
                    <strong className={`numeric ${tone(metric.beat_miss_pct)}`}>{signedPct(metric.beat_miss_pct)}</strong>
                  </div>
                ))}
              </article>
            ))}
          </div>
        </details>

        <details className="card cardStandard consensusDisclosure">
          <summary><span><span className="label">DETALJER</span><h2>Kilder og metode</h2></span><b>Vis</b></summary>
          <div className="sourceList consensusSourceList">
            {(data.sources ?? []).map((source) => <div key={source.label}><span>{source.label}</span><strong><SourceLink url={source.url}>{source.source}</SourceLink></strong></div>)}
          </div>
          <p className="consensusNote">Kursmål er offentlig analytikerdekning. Kvartalsestimater og beat/miss vises bare når de kan knyttes til en verifisert offentlig meglerkilde.</p>
        </details>
      </section>
    </div>
  );
}
