import { useMemo, useState } from "react";
import LoadingPlaceholder from "./LoadingPlaceholder";
import { usePollingResource } from "./usePollingResource";
import { usePageUpdate } from "./pageUpdateStatus";
import { focusPublicationDates } from "./focusPublicationSchedule";
import "./brazil-page.css";

type Tone = "positive" | "negative" | "neutral";
type Signal = { tone: Tone; label: string };
type SeriesPoint = { date: string; value: number | null };
type Metric = {
  key: string;
  label: string;
  unit: string;
  date?: string;
  value?: number | null;
  previous_value?: number | null;
  change?: number | null;
  change_1m_pct?: number | null;
  series?: SeriesPoint[];
  source?: string;
  source_url?: string;
  bemobi_impact?: string;
  signal?: Signal;
};
type FocusPoint = {
  median?: number | null;
  mean?: number | null;
  min?: number | null;
  max?: number | null;
  respondents?: number;
  survey_date?: string;
};
type FocusValues = Record<string, Record<string, FocusPoint>>;
type FocusTrendPoint = {
  year?: number;
  current?: number | null;
  previous?: number | null;
  change?: number | null;
  change_bp?: number | null;
  current_survey_date?: string | null;
  previous_survey_date?: string | null;
};
type FocusTrend = {
  ready?: boolean;
  comparison_year?: number;
  comparison_years?: number[];
  current_ref_date?: string;
  history?: Array<{ date: string; values: Record<string, Record<string, number>> }>;
  comparisons?: Record<string, {
    ready?: boolean;
    target_date?: string;
    ref_date?: string;
    points?: Record<string, FocusTrendPoint>;
    points_by_year?: Record<string, Record<string, FocusTrendPoint>>;
  }>;
};
type InvestorDriver = { tone: Tone; label: string; summary: string };
type InvestorSummary = {
  tone?: Tone;
  headline?: string;
  score?: number;
  method?: string;
  drivers?: {
    valuation?: InvestorDriver;
    operations?: InvestorDriver;
    nav_fx?: InvestorDriver;
  };
  rate_path?: {
    current?: number | null;
    current_year_estimate?: number | null;
    next_year_estimate?: number | null;
    expected_change_to_current_year_bp?: number | null;
    expected_change_to_next_year_bp?: number | null;
    expected_change_current_to_next_year_bp?: number | null;
  };
};
type CalendarExpectation = {
  label?: string;
  value?: number | null;
  unit?: string;
  survey_date?: string;
  respondents?: number;
  event_consensus?: boolean;
  provider?: string;
  previous?: string | null;
  release_at_utc?: string | null;
};
type CalendarEvent = {
  date: string;
  name: string;
  kind: string;
  source: string;
  source_url: string;
  reference?: string | null;
  importance: string;
  bemobi_impact: string;
  expectation?: CalendarExpectation | null;
};
type LatestHighMacroRelease = {
  date: string;
  release_at_utc?: string | null;
  name?: string | null;
  kind?: string | null;
  importance: "Høy";
  actual?: string | null;
  actual_value?: number | null;
  forecast?: string | null;
  forecast_value?: number | null;
  previous?: string | null;
  unit?: string | null;
  surprise?: number | null;
  bemobi_impact?: string | null;
  source?: string | null;
  source_url?: string | null;
};
type BrazilPayload = {
  ready: boolean;
  as_of_date: string;
  generated_at?: string;
  source_status?: Record<string, { ready?: boolean; fallback?: boolean; fallback_source?: string }>;
  snapshot_stale?: boolean;
  snapshot_unavailable?: boolean;
  metrics?: Record<string, Metric>;
  focus?: {
    ready?: boolean;
    values?: FocusValues;
    source?: string;
    source_url?: string;
    note?: string;
    fallback?: boolean;
    focus_meta?: {
      ref_date?: string;
      publication_date?: string;
      current_year?: number;
      next_year?: number;
      latest_available_ref_date?: string;
      age_days?: number;
      stale?: boolean;
    };
  };
  focus_trend?: FocusTrend;
  investor_summary?: InvestorSummary;
  calendar?: CalendarEvent[];
  calendar_note?: string;
  latest_high_importance_release?: LatestHighMacroRelease | null;
  sources?: Array<{ name: string; url: string }>;
};
type EconomicNavPayload = {
  ready?: boolean;
  nav_per_share?: number | null;
  composition?: Array<{
    key?: string;
    label?: string;
    per_share_nok?: number | null;
    amount_mnok?: number | null;
  }> | null;
};

const REFRESH_MS = 30 * 60 * 1000;

function hasMissingBrazilData(data: BrazilPayload) {
  if (data.snapshot_unavailable || !data.as_of_date) return true;
  const year = data.focus?.focus_meta?.current_year ?? Number(data.as_of_date.slice(0, 4));
  return !data.ready
    || ["selic", "ipca_12m", "ibc_br", "ibc_services", "brl_nok"].some((key) => data.metrics?.[key]?.value == null)
    || !data.focus?.ready
    || [year, year + 1].some((y) => ["selic", "ipca", "gdp"].some((key) => (
      data.focus_trend?.comparisons?.["30d"]?.points_by_year?.[String(y)]?.[key]?.change == null
    )));
}

// Cached optional calendar sources are informational, not broken core macro data.
const CORE_SOURCE_NAMES: Record<string, string> = {
  selic: "styringsrente",
  ipca_12m: "inflasjon",
  ibc_br: "økonomisk aktivitet",
  ibc_services: "tjenesteaktivitet",
  brl_nok: "BRL/NOK",
  focus: "Focus-prognoser",
};

const OPTIONAL_SOURCE_NAMES: Record<string, string> = {
  focus_trend: "Focus-historikk",
  focus_event_expectations: "hendelsesprognoser",
  investing_event_expectations: "kalenderdata fra Investing.com",
  latest_high_macro: "siste makropublisering",
};

function fallbackSources(data: BrazilPayload) {
  const sourceStatus = data.source_status ?? {};
  const mirrored = Object.entries(sourceStatus).filter(([, status]) => status.fallback_source === "BCB_GITHUB_MIRROR").map(([key]) => CORE_SOURCE_NAMES[key] ?? OPTIONAL_SOURCE_NAMES[key] ?? key);
  const core = Object.entries(CORE_SOURCE_NAMES)
    .filter(([key]) => sourceStatus[key]?.fallback_source !== "BCB_GITHUB_MIRROR" && (sourceStatus[key]?.fallback || (key === "focus" && data.focus?.fallback)))
    .map(([, label]) => label);
  const optional = Object.entries(sourceStatus)
    .filter(([key, status]) => !(key in CORE_SOURCE_NAMES) && status.fallback && status.fallback_source !== "BCB_GITHUB_MIRROR")
    .map(([key]) => OPTIONAL_SOURCE_NAMES[key] ?? key.replaceAll("_", " "));
  return { core, optional, mirrored };
}

function hasCachedBrazilData(data: BrazilPayload) {
  return Boolean(data.focus?.fallback)
    || Object.values(data.source_status ?? {}).some((status) => status.fallback);
}

function shouldRetryBrazil(data: BrazilPayload) {
  return hasMissingBrazilData(data) || hasCachedBrazilData(data);
}

const METRIC_LABELS: Record<string, string> = {
  brl_nok: "Valutakurs for brasilianske real",
  selic: "Styringsrenten",
  ipca_12m: "Prisvekst siste 12 måneder",
  ibc_br: "Økonomisk aktivitet",
  ibc_services: "Aktivitet i tjenestenæringene",
};

const FOCUS_ROW_LABELS: Record<string, string> = {
  selic: "Styringsrenten",
  ipca: "Prisvekst",
  gdp: "Økonomisk vekst (BNP)",
  usd_brl: "Valutakurs (USD/BRL)",
};

function eventLabel(event: CalendarEvent) {
  const labels: Record<string, string> = {
    copom: "Rentebeslutning fra sentralbanken",
    inflation: event.name.includes("15") ? "Foreløpig prisvekst" : "Prisvekst",
    gdp: event.name.replace("BNP", "Økonomisk vekst (BNP)"),
    services: "Aktivitet i tjenestenæringene",
    retail: "Omsetning i detaljhandelen",
    activity: "Samlet økonomisk aktivitet",
    labor: "Arbeidsledighet",
  };
  return labels[event.kind] ?? event.name;
}

function latestMacroLabel(release: LatestHighMacroRelease) {
  if (release.kind === "copom") return "Rentebeslutning fra sentralbanken";
  if (release.kind === "inflation") return release.name?.includes("15") ? "Foreløpig prisvekst" : "Prisvekst";
  return release.name || "Makropublisering";
}

function financialText(value?: string | null) {
  if (!value) return "";
  return value
    .replaceAll("Lavere Selic", "Lavere styringsrente")
    .replaceAll("Selic", "styringsrenten")
    .replaceAll("IBC-Br", "målet for økonomisk aktivitet")
    .replaceAll("BCB Focus", "markedsundersøkelsen til Brasils sentralbank")
    .replaceAll("Focus-data", "data fra markedsundersøkelsen")
    .replaceAll("Focus", "markedsundersøkelsen")
    .replaceAll("multippel-ekspansjon", "høyere verdsettelse")
    .replaceAll("multippel", "verdsettelse");
}

function number(value?: number | null, digits = 2) {
  if (value == null || !Number.isFinite(value)) return "–";
  return value.toLocaleString("nb-NO", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function signed(value?: number | null, digits = 2) {
  if (value == null || !Number.isFinite(value)) return "–";
  return `${value > 0 ? "+" : ""}${number(value, digits)}`;
}

function signedBp(value?: number | null) {
  if (value == null || !Number.isFinite(value)) return "–";
  return `${value > 0 ? "+" : ""}${number(value, 0)} bp`;
}

function dateLabel(value?: string | null) {
  if (!value) return "–";
  const [year, month, day] = value.slice(0, 10).split("-");
  return year && month && day ? `${day}.${month}.${year}` : value;
}

function norwayReleaseTime(value?: string | null) {
  if (!value) return null;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return null;
  return new Intl.DateTimeFormat("nb-NO", {
    timeZone: "Europe/Oslo",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(parsed);
}

function toneLabel(tone?: Tone) {
  if (tone === "positive") return "POSITIV FOR BEMOBI";
  if (tone === "negative") return "NEGATIV FOR BEMOBI";
  return "NØYTRAL FOR BEMOBI";
}

function rateExpectationText(
  estimate?: number | null,
  changeBp?: number | null,
  year?: number,
) {
  if (estimate == null || !Number.isFinite(estimate) || changeBp == null || !Number.isFinite(changeBp) || year == null) {
    return "Markedsforventningene brukes til å vise den forventede rentebanen fremover.";
  }
  if (changeBp === 0) {
    return `Markedskonsensus venter ${number(estimate, 2)} % styringsrente ved utgangen av ${year}, uendret fra i dag.`;
  }
  return `Markedskonsensus venter ${number(estimate, 2)} % styringsrente ved utgangen av ${year}, ${number(Math.abs(changeBp), 0)} bp ${changeBp < 0 ? "lavere" : "høyere"} enn i dag.`;
}

function trendPoint(data: BrazilPayload, period: string, key: string, year?: number): FocusTrendPoint | undefined {
  const comparison = data.focus_trend?.comparisons?.[period];
  if (year != null) {
    return comparison?.points_by_year?.[String(year)]?.[key]
      ?? (data.focus_trend?.comparison_year === year ? comparison?.points?.[key] : undefined);
  }
  return comparison?.points?.[key];
}

function trendTone(point: FocusTrendPoint | undefined, positiveWhenLower: boolean) {
  const change = point?.change;
  if (change == null || !Number.isFinite(change) || change === 0) return "";
  const positive = positiveWhenLower ? change < 0 : change > 0;
  return positive ? "positive" : "negative";
}

function FocusChangeCell({ point, unit, positiveWhenLower }: {
  point?: FocusTrendPoint;
  unit: "bp" | "pp";
  positiveWhenLower: boolean;
}) {
  const forecast = (value?: number | null) =>
    value == null || !Number.isFinite(value) ? "–" : `${number(value, 2)} %`;
  const change = unit === "bp" ? point?.change_bp : point?.change;
  const delta = change == null || !Number.isFinite(change)
    ? "–"
    : unit === "bp" ? signedBp(change) : `${signed(change, 2)} pp`;
  return (
    <td>
      <div className="brazilFocusChangeValues numeric">
        <span className="brazilFocusForecasts">
          {forecast(point?.previous)} → {forecast(point?.current)}
        </span>
        <strong className={trendTone(point, positiveWhenLower)}>
          {delta === "–" ? delta : `(${delta})`}
        </strong>
      </div>
    </td>
  );
}

function Sparkline({ points }: { points?: SeriesPoint[] }) {
  const path = useMemo(() => {
    const values = (points ?? [])
      .filter((item): item is SeriesPoint & { value: number } => item.value != null && Number.isFinite(item.value))
      .slice(-18);
    if (values.length < 2) return null;
    const min = Math.min(...values.map((item) => item.value));
    const max = Math.max(...values.map((item) => item.value));
    const span = Math.max(max - min, 0.000001);
    return values.map((item, index) => {
      const x = (index / (values.length - 1)) * 100;
      const y = 32 - ((item.value - min) / span) * 28;
      return `${x.toFixed(2)},${y.toFixed(2)}`;
    }).join(" ");
  }, [points]);

  if (!path) return <div className="brazilSparkEmpty">Historikk mangler</div>;
  return (
    <svg aria-hidden="true" className="brazilSpark" preserveAspectRatio="none" viewBox="0 0 100 36">
      <polyline fill="none" points={path} stroke="currentColor" strokeWidth="1.8" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

function MetricCard({ metric }: { metric?: Metric }) {
  if (!metric) return null;
  const digits = metric.key === "brl_nok" ? 4 : 2;
  const secondary = metric.key === "brl_nok"
    ? `${signed(metric.change_1m_pct, 1)} % siste måned`
    : metric.change != null
      ? `${signed(metric.change, 2)} pp siden forrige observasjon`
      : metric.key.startsWith("ibc_")
        ? "Sesongjustert månedsendring"
        : "Siste observasjon";
  return (
    <article className="brazilDetailMetric">
      <div className="brazilMetricTop">
        <span className="label">{(METRIC_LABELS[metric.key] ?? metric.label).toUpperCase()}</span>
        <span className={`brazilSignal ${metric.signal?.tone ?? "neutral"}`}>{financialText(metric.signal?.label) || "Nøytral"}</span>
      </div>
      <strong className="numeric">{number(metric.value, digits)} <small>{metric.unit.replace("% p.a.", "% per år")}</small></strong>
      <span>{secondary}</span>
      <Sparkline points={metric.series} />
      <p>{financialText(metric.bemobi_impact)}</p>
      <small className="numeric">{metric.source} · {dateLabel(metric.date)}</small>
    </article>
  );
}

function FocusTable({ focus, year }: { focus?: FocusValues; year: number }) {
  const rows = [
    { key: "selic", unit: "%" },
    { key: "ipca", unit: "%" },
    { key: "gdp", unit: "%" },
    { key: "usd_brl", unit: "BRL" },
  ];
  return (
    <div className="brazilTableWrap">
      <table className="brazilTable">
        <thead><tr><th>Indikator</th><th>{year}</th><th>{year + 1}</th><th>Sist målt</th></tr></thead>
        <tbody>
          {rows.map((row) => {
            const current = focus?.[row.key]?.[String(year)];
            const next = focus?.[row.key]?.[String(year + 1)];
            return (
              <tr key={row.key}>
                <td><strong>{FOCUS_ROW_LABELS[row.key]}</strong></td>
                <td className="numeric">{number(current?.median, 2)} {row.unit}</td>
                <td className="numeric">{number(next?.median, 2)} {row.unit}</td>
                <td className="numeric">{dateLabel(current?.survey_date ?? next?.survey_date)}{current?.survey_date && next?.survey_date && current.survey_date !== next.survey_date ? ` / ${dateLabel(next.survey_date)}` : ""}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function CompactEvent({ event }: { event: CalendarEvent }) {
  const releaseTime = norwayReleaseTime(event.expectation?.release_at_utc);
  const expectation = event.expectation?.event_consensus ? event.expectation : null;
  return (
    <article className="brazilCompactEvent">
      <div className="brazilCompactEventDate">
        <strong className="numeric">{dateLabel(event.date).slice(0, 5)}</strong>
        {releaseTime ? <small>kl. {releaseTime}</small> : null}
      </div>
      <div>
        <div className="brazilCompactEventTitle">
          <strong>{eventLabel(event)}</strong>
          <span className={`brazilImportance ${event.importance.startsWith("Høy") ? "high" : "medium"}`}>{event.importance}</span>
        </div>
        <p>{financialText(event.bemobi_impact)}</p>
      </div>
      <div className="brazilCompactConsensus">
        <span className="label">KONSENSUS</span>
        <strong className="numeric">{expectation ? `${number(expectation.value, 2)}${expectation.unit ? ` ${expectation.unit}` : ""}` : "–"}</strong>
        {expectation?.previous ? <small>Forrige: {expectation.previous}</small> : null}
      </div>
    </article>
  );
}

const FOCUS_INDICATORS = [
  { key: "selic", label: "Styringsrente", unit: "%" },
  { key: "ipca", label: "Inflasjon", unit: "%" },
  { key: "gdp", label: "BNP-vekst", unit: "%" },
  { key: "usd_brl", label: "USD/BRL", unit: "BRL" },
] as const;
const FOCUS_RANGES = [30, 90, 180, 365, 730] as const;

function focusCutoff(day: string, days: number) {
  const date = new Date(day + "T00:00:00Z");
  date.setUTCDate(date.getUTCDate() - days);
  return Number.isFinite(date.getTime()) ? date.toISOString().slice(0, 10) : "";
}

function focusSeries(data: BrazilPayload, year: number, key: string): Array<{date: string; value: number}> {
  const points = new Map<string, number>();
  const end = data.focus_trend?.current_ref_date ?? data.focus?.focus_meta?.ref_date ?? data.as_of_date;
  function add(day?: string | null, value?: number | null) {
    if (day && /^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isFinite(Date.parse(day)) && day <= end && value != null && Number.isFinite(value)) points.set(day, value);
  }
  for (const row of data.focus_trend?.history ?? []) add(row.date, row.values?.[String(year)]?.[key]);
  for (const period of ["7d", "30d"]) {
    const point = trendPoint(data, period, key, year);
    add(point?.previous_survey_date, point?.previous);
    add(point?.current_survey_date, point?.current);
  }
  const current = data.focus?.values?.[key]?.[String(year)];
  add(current?.survey_date, current?.median);
  return [...points].sort(([a], [b]) => a.localeCompare(b)).map(([date, value]) => ({ date, value }));
}

function focusRevision(data: BrazilPayload, year: number, key: string, days: number) {
  const current = data.focus?.values?.[key]?.[String(year)];
  if (current?.median == null || !Number.isFinite(current.median) || !current.survey_date) return null;
  const target = focusCutoff(current.survey_date, days);
  if (!target) return null;
  const earliest = focusCutoff(target, 7);
  const candidates = focusSeries(data, year, key).filter(p => p.date <= target && p.date >= earliest);
  const previous = candidates[candidates.length - 1];
  return previous ? { delta: current.median - previous.value, date: previous.date } : null;
}

function FocusHistoryPanel({ data, currentYear, nextYear }: { data: BrazilPayload; currentYear: number; nextYear: number }) {
  const [selectedYear, setSelectedYear] = useState(nextYear);
  const [indicator, setIndicator] = useState<string>("selic");
  const [range, setRange] = useState<number>(90);
  const year = selectedYear === currentYear || selectedYear === nextYear ? selectedYear : nextYear;
  const selected = FOCUS_INDICATORS.find(item => item.key === indicator) ?? FOCUS_INDICATORS[0];
  const all = focusSeries(data, year, selected.key);
  const end = all[all.length - 1]?.date;
  const start = end ? focusCutoff(end, range) : "";
  const points = all.filter(point => point.date >= start);
  const current = data.focus?.values?.[selected.key]?.[String(year)];
  const min = points.length ? Math.min(...points.map(p => p.value)) : 0;
  const max = points.length ? Math.max(...points.map(p => p.value)) : 0;
  const x0 = points.length ? Date.parse(points[0].date) : 0;
  const x1 = points.length ? Date.parse(points[points.length - 1].date) : 0;
  const coords = points.map(p => ({
    x: 10 + (Date.parse(p.date) - x0) / Math.max(x1 - x0, 1) * 280,
    y: max === min ? 50 : 88 - (p.value - min) / (max - min) * 76,
    ...p,
  }));
  return (
    <section className="brazilResearchGrid">
      <article className="card brazilFocusHistory">
        <span className="label">FOCUS-HISTORIKK</span>
        <h2>Utvikling i markedsforventningene</h2>
        <div className="brazilFocusControls">
          <label>Indikator <select value={selected.key} onChange={e => setIndicator(e.target.value)}>{FOCUS_INDICATORS.map(item => <option key={item.key} value={item.key}>{item.label}</option>)}</select></label>
          <label>Prognoseår <select value={year} onChange={e => setSelectedYear(Number(e.target.value))}><option value={currentYear}>{currentYear}</option><option value={nextYear}>{nextYear}</option></select></label>
          <label>Periode <select value={range} onChange={e => setRange(Number(e.target.value))}>{FOCUS_RANGES.map((days, index) => <option key={days} value={days}>{[1, 3, 6, 12, 24][index]} mnd.</option>)}</select></label>
        </div>
        <strong className="brazilFocusCurrent numeric">{number(current?.median)} {selected.unit}</strong>
        <small className="brazilDataDate">Målt {dateLabel(current?.survey_date)}</small>
        {coords.length >= 2 ? <>
          <div className="brazilFocusAxis numeric"><span>{number(max)} {selected.unit}</span><span>{number(min)} {selected.unit}</span></div>
          <svg className="brazilFocusChart" viewBox="0 0 300 100" role="img" aria-label={selected.label + " – historiske Focus-medianer for " + year}>
            <path d="M10 12 H290 M10 50 H290 M10 88 H290" stroke="currentColor" strokeOpacity=".15" fill="none"/>
            <polyline points={coords.map(p => p.x + "," + p.y).join(" ")} fill="none" stroke="currentColor" strokeWidth="1.6" vectorEffect="non-scaling-stroke"/>
            {coords.map(p => <circle key={p.date} cx={p.x} cy={p.y} r="1.7" fill="currentColor"><title>{dateLabel(p.date)}: {number(p.value)} {selected.unit}</title></circle>)}
          </svg>
          <div className="brazilFocusDates numeric"><span>{dateLabel(points[0].date)}</span><span>{dateLabel(end)}</span></div>
          <small className="brazilDataDate">{points.length} faktiske observasjoner. {points[0].date > focusCutoff(start, -7) ? "Historikken dekker ikke hele valgt periode." : "Viser tilgjengelige måledatoer."}</small>
        </> : <p className="brazilDataDate">For lite historikk for valgt indikator og prognoseår.</p>}
        <details><summary>Vis måleverdier</summary><div className="brazilTableWrap"><table className="brazilTable"><thead><tr><th>Dato</th><th>Median</th></tr></thead><tbody>{points.map(p => <tr key={p.date}><td>{dateLabel(p.date)}</td><td>{number(p.value)} {selected.unit}</td></tr>)}</tbody></table></div></details>
      </article>
      <article className="card brazilRevisionCard">
        <span className="label">PROGNOSEREVISJONER</span>
        <h2>Endringer for {year}</h2>
        <div className="brazilTableWrap"><table className="brazilTable brazilRevisionTable"><thead><tr><th>Indikator</th><th>Nå</th><th>7d</th><th>30d</th><th>90d</th></tr></thead><tbody>
          {FOCUS_INDICATORS.map(item => <tr key={item.key}><td>{item.label}</td><td className="numeric">{number(data.focus?.values?.[item.key]?.[String(year)]?.median)} {item.unit}</td>{[7,30,90].map(days => {
            const revision = focusRevision(data, year, item.key, days);
            const tone = !revision || revision.delta === 0 || item.key === "usd_brl" ? "" : (item.key === "gdp" ? revision.delta > 0 : revision.delta < 0) ? "positive" : "negative";
            return <td key={days} className={"numeric " + tone} title={revision ? "Sammenlignet med " + dateLabel(revision.date) : "Mangler sammenlignbar måling"}>{revision ? item.key === "selic" || item.key === "ipca" ? signedBp(revision.delta * 100) : signed(revision.delta, 2) + (item.key === "gdp" ? " pp" : " BRL") : "–"}</td>;
          })}</tr>)}
        </tbody></table></div>
        <p className="brazilDataDate">Nærmeste måling på eller inntil 7 dager før referansedatoen. Manglende historikk vises med tankestrek. USD/BRL er ikke BRL/NOK.</p>
        <p className="brazilDataDate">Focus viser markedsaktørenes medianprognoser, ikke sentralbankens egne forventninger. bp = basispunkter, pp = prosentpoeng.</p>
      </article>
    </section>
  );
}

type MarketPeriod = {
  start_date: string;
  BMOB3?: number | null;
  IBOV?: number | null;
  SMLL?: number | null;
  BRL_NOK?: number | null;
  BMOB3_NOK?: number | null;
  BMOB3_minus_IBOV_pp?: number | null;
  BMOB3_minus_SMLL_pp?: number | null;
};
type BrazilMarket = {
  ready: boolean;
  end_date?: string;
  fetched_at?: string;
  stale?: boolean;
  periods?: Record<string, MarketPeriod>;
};

function BrazilMarketCard() {
  const {data, refreshFailed} = usePollingResource<BrazilMarket>("/api/brazil/market", REFRESH_MS);
  const [period, setPeriod] = useState("20d");
  const options = [["1d", "1 dag"], ["5d", "5 dager"], ["20d", "20 dager"], ["ytd", "Hittil i år"], ["1y", "1 år"]];
  const selected = data?.periods?.[period];
  const rows = [
    ["Bemobi", selected?.BMOB3],
    ["Ibovespa", selected?.IBOV],
    ["Small Cap (SMLL)", selected?.SMLL],
    ["BRL/NOK", selected?.BRL_NOK],
    ["Bemobi målt i NOK", selected?.BMOB3_NOK],
  ] as const;
  const scale = Math.max(1, ...rows.map(([,value]) => typeof value === "number" && Number.isFinite(value) ? Math.abs(value) : 0));
  return (
    <section className="card brazilMarketCard">
      <div className="sectionHeading compactHeading"><div><span className="label">MARKEDSUTVIKLING</span><h2>Bemobi mot det brasilianske markedet</h2></div></div>
      <div className="brazilMarketPeriods" role="group" aria-label="Periode">
        {options.map(([key,label]) => <button type="button" key={key} aria-pressed={period === key} onClick={() => setPeriod(key)}>{label}</button>)}
      </div>
      {!data?.ready ? <p className="brazilDataDate">{refreshFailed || data ? "Indekshistorikk er foreløpig utilgjengelig. Øvrige Brasil-data påvirkes ikke." : "Henter mellomlagret markedshistorikk…"}</p> : <>
        <p className="brazilDataDate">D−1 · {dateLabel(selected?.start_date)} – {dateLabel(data.end_date)}{data.stale || refreshFailed ? " · Sist tilgjengelige data" : ""}</p>
        {!selected ? <p className="brazilDataDate">Historikken dekker ikke valgt periode.</p> : <>
        <div className="brazilMarketRows">
          {rows.map(([label,value]) => {
            const valid = typeof value === "number" && Number.isFinite(value);
            const tone = valid && value !== 0 ? value > 0 ? "positive" : "negative" : "";
            return <div className="brazilMarketRow" key={label}><span>{label}</span><div className="brazilMarketTrack" aria-hidden="true">{valid && <div className={"brazilMarketBar " + tone} style={{width: Math.abs(value) / scale * 50 + "%", left: value >= 0 ? "50%" : (50 - Math.abs(value) / scale * 50) + "%"}} />}</div><strong className={"numeric " + tone}>{valid ? signed(value, 2) + " %" : "–"}</strong></div>;
          })}
        </div>
        <div className="brazilMarketRelative">
          <span>Bemobi mot Ibovespa <strong className="numeric">{selected.BMOB3_minus_IBOV_pp == null ? "–" : signed(selected.BMOB3_minus_IBOV_pp) + " pp"}</strong></span>
          <span>Bemobi mot SMLL <strong className="numeric">{selected.BMOB3_minus_SMLL_pp == null ? "–" : signed(selected.BMOB3_minus_SMLL_pp) + " pp"}</strong></span>
        </div>
        </>}
      </>}
      <p className="brazilDataDate">Kilder: B3 (offisielle sluttkurser og totalavkastningsindekser), Norges Bank/ECB (referansekurser). Bemobi vises som prisavkastning uten utbytte; differanser mot indeksene er derfor ikke sammenlignbare totalavkastninger. Manglende eksakte måledatoer vises med tankestrek.</p>
    </section>
  );
}

type FiscalMetric = {
  sgs: number;
  date: string;
  value: number;
  change_12m_pp: number;
  reference_date_12m: string;
  series: SeriesPoint[];
  source_url: string;
  stale: boolean;
};
type FiscalPayload = {
  ready: boolean;
  fetched_at?: string;
  channel?: string;
  metrics?: Record<string, FiscalMetric>;
};

function BrazilFiscalCard() {
  const {data, refreshFailed} = usePollingResource<FiscalPayload>("/api/brazil/fiscal", REFRESH_MS);
  const metrics = [
    {key: "gross_debt", label: "Offentlig bruttogjeld", detail: "Bruttogjeld i offentlig forvaltning / BNP"},
    {key: "primary_financing_need", label: "Primært finansieringsbehov", detail: "Konsolidert offentlig sektor, siste 12 måneder / BNP"},
  ];
  return <section className="card brazilFiscalCard">
    <div className="sectionHeading compactHeading"><div><span className="label">FINANSPOLITIKK</span><h2>Offentlig gjeld og primærbalanse</h2></div></div>
    {!data?.ready ? <p className="brazilDataDate">{data || refreshFailed ? "Finanspolitiske data er foreløpig utilgjengelige." : "Henter mellomlagrede finanspolitiske data…"}</p> :
      <div className="brazilFiscalGrid">
        {metrics.map(({key,label,detail}) => {
          const metric = data.metrics?.[key];
          const month = metric ? new Date(metric.date + "T12:00:00Z").toLocaleDateString("nb-NO", {month:"long",year:"numeric",timeZone:"UTC"}) : null;
          return <article key={key} className="brazilFiscalMetric">
            <span className="label">{label}</span>
            <strong className="numeric brazilFiscalValue">{number(metric?.value)} %</strong>
            <small>{detail}</small>
            {metric && <>
              <span className="brazilDataDate">{month} · {metric.stale || refreshFailed ? "Sist tilgjengelige data" : "Siste observasjon"}</span>
              <span className="numeric">12 mnd: {signed(metric.change_12m_pp)} pp</span>
              {key === "primary_financing_need" && <small>{metric.value > 0 ? "Primærunderskudd" : metric.value < 0 ? "Primæroverskudd" : "Primærbalanse"}</small>}
              <Sparkline points={metric.series} />
              <a href={metric.source_url} target="_blank" rel="noreferrer">BCB / SGS {metric.sgs}</a>
            </>}
          </article>;
        })}
      </div>}
    <p className="brazilDataDate">Offisielle BCB-data innhentet via GitHub Actions og lagret separat. Månedlige observasjoner, ikke sanntid. Positivt primært finansieringsbehov betyr underskudd; negativt betyr overskudd. Gjeld og finansieringsbehov har forskjellig sektordekning.</p>
  </section>;
}

const PARLIAMENT_THEMES: Record<number,string> = {
  40: "Økonomi", 70: "Offentlige finanser og budsjett", 66: "Industri, handel og tjenester",
  55: "Internasjonale relasjoner og utenrikshandel", 52: "Pensjon og sosiale ytelser",
};
type ParliamentProposal = {
  id: number; type: string; number: number; year: number; themes: number[];
  date: string; kind: "presented" | "procedure"; summary_pt: string; description_pt: string; url: string;
};
type ParliamentVote = {id: string; date: string; description_pt: string; url: string};
type ParliamentPayload = {
  ready: boolean; stale?: boolean; fetched_at?: string; as_of_date?: string;
  proposals?: ParliamentProposal[]; votes?: ParliamentVote[];
};

function BrazilParliamentCard() {
  const {data, refreshFailed} = usePollingResource<ParliamentPayload>("/api/brazil/parliament", REFRESH_MS);
  const [theme, setTheme] = useState("all");
  const [expanded, setExpanded] = useState(false);
  const proposals = (data?.proposals || []).filter(row => theme === "all" || row.themes.includes(Number(theme)));
  const votes = data?.votes || [];
  const officialBase = "https://dadosabertos.camara.leg.br/api/v2/";
  return <section className="card brazilParliamentCard">
    <div className="sectionHeading compactHeading"><div><span className="label">LOVBEHANDLING</span><h2>Parlamentariske hendelser</h2></div></div>
    <p className="brazilDataDate">Utvalg fra Deputertkammeret: siste 30 dager, inntil tre saker per tema, prioritert etter saks-ID. Ikke en fullstendig oversikt.</p>
    {!data?.ready ? <p className="brazilDataDate">{data || refreshFailed ? "Parlamentariske data er foreløpig utilgjengelige." : "Henter mellomlagrede parlamentariske data…"}</p> : <>
      <p className="brazilDataDate">{data.stale || refreshFailed ? "Sist tilgjengelige utvalg" : "Utvalg kontrollert"}: {dateLabel(data.as_of_date)}</p>
      <label className="brazilParliamentFilter">Tema <select value={theme} onChange={event => {setTheme(event.target.value); setExpanded(false);}}><option value="all">Alle temaer</option>{Object.entries(PARLIAMENT_THEMES).map(([code,label])=><option key={code} value={code}>{label}</option>)}</select></label>
      {proposals.length === 0 ? <p>Ingen saker i dette utvalget.</p> : <div className="brazilParliamentList">
        {(expanded ? proposals : proposals.slice(0,5)).map(row=><article key={row.id}>
          <div className="brazilParliamentMeta"><span>{dateLabel(row.date)}</span><span>{row.kind === "presented" ? "Forslag fremlagt" : "Registrert saksbehandling"}</span></div>
          <a href={officialBase+"proposicoes/"+row.id} target="_blank" rel="noreferrer"><strong>{row.type} {row.number}/{row.year}</strong></a>
          <small>{row.themes.map(code=>PARLIAMENT_THEMES[code]).filter(Boolean).join(" · ")}</small>
          <p lang="pt-BR">{row.summary_pt}</p>
          {row.kind === "procedure" && <small lang="pt-BR">{row.description_pt}</small>}
        </article>)}
      </div>}
      {proposals.length>5 && <button type="button" onClick={()=>setExpanded(!expanded)}>{expanded ? "Vis færre saker" : "Vis alle "+proposals.length+" saker"}</button>}
      <details className="brazilParliamentVotes"><summary>Registrerte avstemninger knyttet til hele utvalget ({votes.length})</summary>
        <p className="brazilDataDate">Avstemningene kan gjelde tilknyttede forslag eller saksbehandling. De er ikke bevis på at en lov er vedtatt. Temafilteret gjelder ikke denne listen.</p>
        {votes.length===0 ? <p>Ingen avstemninger i dette utvalget.</p> : votes.map(row=><div key={row.id}><small>{dateLabel(row.date)}</small> <a href={officialBase+"votacoes/"+encodeURIComponent(row.id)} target="_blank" rel="noreferrer" lang="pt-BR">{row.description_pt}</a></div>)}
      </details>
    </>}
    <p className="brazilDataDate">Kilde: <a href="https://dadosabertos.camara.leg.br/" target="_blank" rel="noreferrer">Câmara dos Deputados – Dados Abertos</a>. Saksbeskrivelsene er originaltekst på portugisisk, eventuelt avkortet. Ingen vurdering av politisk risiko eller markedseffekt.</p>
  </section>;
}

type YieldQuote = {maturity: string; buy: number; sell: number};
type YieldRow = {date: string; value: number; lower: YieldQuote; upper: YieldQuote};
type YieldPayload = {
  ready: boolean; date?: string; value?: number; stale?: boolean;
  rows?: YieldRow[]; comparisons?: Record<string,{date:string;change_bp:number}|null>;
};
function BrazilTreasuryYieldCard() {
  const {data,refreshFailed}=usePollingResource<YieldPayload>("/api/brazil/treasury-yield",REFRESH_MS);
  const [range,setRange]=useState(365);
  const all=data?.rows || [];
  const latest=all[all.length-1];
  const lastTime=latest ? Date.parse(latest.date) : 0;
  const startTime=lastTime-range*86400000;
  const rows=all.filter(row=>Date.parse(row.date)>=startTime);
  const values=rows.map(row=>row.value);
  const min=values.length ? Math.min(...values)-0.1 : 0;
  const max=values.length ? Math.max(...values)+0.1 : 1;
  const x=(row:YieldRow)=>45+(Date.parse(row.date)-startTime)/(lastTime-startTime)*520;
  const y=(v:number)=>115-(v-min)/(max-min)*100;
  const segments:string[]=[];
  let last:YieldRow|undefined;
  for(const row of rows) {
    if(!last || Date.parse(row.date)-Date.parse(last.date)>7*86400000) segments.push("");
    segments[segments.length-1]+=(segments[segments.length-1]?" L":"M")+x(row).toFixed(2)+" "+y(row.value).toFixed(2);
    last=row;
  }
  return <section className="card brazilYieldCard">
    <div className="sectionHeading compactHeading"><div><span className="label">STATSRISIKO / RENTER</span><h2>Estimert nominell tiårsrente</h2></div></div>
    {!data?.ready ? <p className="brazilDataDate">{data || refreshFailed ? "Rentedata er foreløpig utilgjengelige." : "Henter mellomlagret rentehistorikk…"}</p> : <>
      <div className="brazilYieldHeadline"><strong className="numeric brazilFiscalValue">{number(data.value)} %</strong><small>{dateLabel(data.date)}{data.stale || refreshFailed ? " · Sist tilgjengelige data":""}</small></div>
      <div className="brazilYieldChanges">{[7,30,90].map(n=>{const d=data.comparisons?.[String(n)];return <div key={n}><small>{n} dager</small><strong className="numeric">{d ? signedBp(d.change_bp) : "–"}</strong>{d && <small>{dateLabel(d.date)}</small>}</div>;})}</div>
      <div className="brazilMarketPeriods" role="group" aria-label="Historikkperiode">{[90,180,365,760].map(n=><button type="button" key={n} aria-pressed={range===n} onClick={()=>setRange(n)}>{n===760?"Maks":n+" d"}</button>)}</div>
      {rows.length>1 && <svg className="brazilYieldChart" viewBox="0 0 580 150" role="img" aria-label="Historisk estimert nominell tiårsrente i prosent">
        {[min,(min+max)/2,max].map(v=><g key={v}><text x="2" y={y(v)+4} fontSize="11" fill="currentColor">{number(v,1)}%</text><line x1="45" x2="565" y1={y(v)} y2={y(v)} stroke="currentColor" opacity=".15"/></g>)}
        {segments.map((path,i)=><path key={i} d={path} fill="none" stroke="currentColor" strokeWidth="1.7"/>)}
        {rows.map(row=><circle key={row.date} cx={x(row)} cy={y(row.value)} r="1.4" fill="currentColor"><title>{dateLabel(row.date)}: {number(row.value)} %</title></circle>)}
        <text x="45" y="142" fontSize="11" fill="currentColor">{dateLabel(new Date(startTime).toISOString().slice(0,10))}</text><text x="565" y="142" textAnchor="end" fontSize="11" fill="currentColor">{dateLabel(latest?.date)}</text>
      </svg>}
      <p className="brazilDataDate">{rows.length} faktiske estimater i valgt periode. Manglende historikk fylles ikke inn.</p>
      {latest && <p className="brazilDataDate">Underliggende forfall: {dateLabel(latest.lower.maturity)} – {dateLabel(latest.upper.maturity)}.</p>}
    </>}
    <p className="brazilDataDate">Estimat i BRL, ikke en offisiell nullkupongkurve: lineær interpolering mellom nærmeste nominelle statsobligasjoner med halvårlig kupong på hver side av ti kalenderår. Gjennomsnitt av oppgitte kjøps- og salgsrenter om morgenen. Maks to år fra tiårsforfall på hver side. Ingen ekstrapolering.</p>
    <p className="brazilDataDate">Kilde: <a href="https://www.tesourotransparente.gov.br/ckan/dataset/taxas-dos-titulos-ofertados-pelo-tesouro-direto" target="_blank" rel="noreferrer">Tesouro Nacional / Tesouro Direto</a>. Bearbeidet datasett tilgjengelig under <a href="https://opendatacommons.org/licenses/odbl/1-0/" target="_blank" rel="noreferrer">ODbL 1.0</a>: <a href="/api/brazil/treasury-yield" target="_blank" rel="noreferrer">Åpne data (JSON)</a>.</p>
  </section>;
}

export default function BrazilPage() {
  const { data, refreshFailed, lastUpdatedAt } = usePollingResource<BrazilPayload>(
    "/api/brazil/dashboard",
    REFRESH_MS,
    true,
    shouldRetryBrazil,
  );
  const { data: economicNav } = usePollingResource<EconomicNavPayload>(
    "/api/dashboard/economic",
    REFRESH_MS,
    true,
  );
  usePageUpdate(data?.generated_at ?? data?.as_of_date, "daily");


  if (!data && !refreshFailed) {
    return <LoadingPlaceholder className="loadingPlaceholderPage" label="Henter makrodata for Brasil" />;
  }
  if (!data || data.snapshot_unavailable) {
    return <section className="card brazilError"><span className="label">BRASIL</span><strong>Brasil-data er midlertidig utilgjengelige</strong><p>Ingen tilstrekkelig oppdaterte, lagrede makrotall er tilgjengelige. En automatisk serverjobb forsøker å hente dem. Ingen NAV-data påvirkes av denne siden.</p></section>;
  }

  const fallback = fallbackSources(data);
  const snapshotUpdated = data.generated_at
    ? new Date(data.generated_at).toLocaleString("nb-NO", {
      timeZone: "Europe/Oslo", day: "2-digit", month: "2-digit",
      year: "numeric", hour: "2-digit", minute: "2-digit",
    })
    : "ukjent tidspunkt";
  const metrics = data.metrics ?? {};
  const summary = data.investor_summary;
  const ratePath = summary?.rate_path;
  const calendar = data.calendar ?? [];
  const nextEvents = calendar.slice(0, 3);
  const currentYear = data.focus?.focus_meta?.current_year ?? Number(data.as_of_date.slice(0, 4));
  const nextYear = data.focus?.focus_meta?.next_year ?? currentYear + 1;
  const currentFocusDate = data.focus?.focus_meta?.ref_date;
  const focusDates = focusPublicationDates(currentFocusDate, data.as_of_date);
  const comparisonFocusDate = data.focus_trend?.comparisons?.["30d"]?.ref_date;
  const selicCurrent30d = trendPoint(data, "30d", "selic", currentYear);
  const selicNext30d = trendPoint(data, "30d", "selic", nextYear);
  const ipcaCurrent30d = trendPoint(data, "30d", "ipca", currentYear);
  const ipcaNext30d = trendPoint(data, "30d", "ipca", nextYear);
  const gdpCurrent30d = trendPoint(data, "30d", "gdp", currentYear);
  const gdpNext30d = trendPoint(data, "30d", "gdp", nextYear);
  const bemobiNavComponent = economicNav?.composition?.find((item) => item.key === "bemobi");
  const bemobiPerShare = bemobiNavComponent?.per_share_nok ?? null;
  const brlNavImpact10 = bemobiPerShare != null && Number.isFinite(bemobiPerShare) ? bemobiPerShare * 0.10 : null;
  const brlNavImpact1 = bemobiPerShare != null && Number.isFinite(bemobiPerShare) ? bemobiPerShare * 0.01 : null;
  const bemobiNavShare = bemobiPerShare != null && economicNav?.nav_per_share != null && economicNav.nav_per_share > 0
    ? bemobiPerShare / economicNav.nav_per_share * 100
    : null;

  return (
    <div className="brazilPage">
      <section className="card brazilInvestorHero">
        <div className="brazilHeroCopy">
          <span className="label">BRASIL / BEMOBI</span>
          <div className="brazilHeroTitleRow">
            <h2>{summary?.headline || "Makrobildet i Brasil"}</h2>
            <span className={`brazilRegime ${summary?.tone ?? "neutral"}`}>{toneLabel(summary?.tone)}</span>
          </div>
          <p>Tre kanaler betyr mest for Otello: rentebanen påvirker Bemobi-verdsettelsen, aktiviteten påvirker driften og BRL/NOK slår direkte inn i NAV.</p>
          {data.snapshot_stale ? <p className="sourceWarn" role="status"><small>Viser sist lagrede Brasil-data, beregnet {snapshotUpdated}. Planlagte oppdateringer forsøker å hente nye tall. Hver indikator beholder sin opprinnelige måledato.</small></p> : null}
          {fallback.mirrored.length > 0 ? <p className="brazilSourceNote"><small>Offisielle BCB-data hentet via reservekanal: {fallback.mirrored.join(", ")}. Direkte innhenting fra Cloudflare er fortsatt utilgjengelig for disse kildene.</small></p> : null}
          {fallback.core.length > 0 ? <p className="sourceWarn" role="status"><small>Midlertidig kildeproblem for {fallback.core.join(", ")}. Siste vellykkede verdier brukes med opprinnelig måledato.</small></p> : null}
          {fallback.optional.length > 0 ? <p className="brazilSourceNote"><small>Supplerende kilder bruker sist lagrede data: {fallback.optional.join(", ")}. Dette påvirker ikke de øvrige makrotallene.</small></p> : null}
          {hasMissingBrazilData(data) ? <p className="sourceWarn" role="status"><small>Noen makrotall eller Focus-sammenligninger mangler fortsatt. Planlagte oppdateringer forsøker å hente disse.</small></p> : null}
        </div>
        <div className="brazilFreshness">
          <span className="label">SIST KONTROLLERT</span>
          <strong className="numeric">{lastUpdatedAt ? lastUpdatedAt.toLocaleTimeString("nb-NO", { timeZone: "Europe/Oslo", hour: "2-digit", minute: "2-digit" }) : "–"}</strong>
          <small className="numeric">{refreshFailed ? "Forrige data beholdt" : `Beregnet ${snapshotUpdated}`}</small>
        </div>
      </section>

      <section className="brazilDriverGrid">
        <article className="card brazilDriverCard">
          <div className="brazilDriverHeader">
            <span className="label">RENTER</span>
            <span className={`brazilSignal ${summary?.drivers?.valuation?.tone ?? "neutral"}`}>{toneLabel(summary?.drivers?.valuation?.tone)}</span>
          </div>
          <div className="brazilRatePath brazilRatePathThree">
            <div><strong className="numeric">{number(ratePath?.current, 2)} %</strong><small>I dag</small></div>
            <span>→</span>
            <div><strong className="numeric">{number(ratePath?.current_year_estimate, 2)} %</strong><small className="numeric">{currentYear}E</small></div>
            <span>→</span>
            <div><strong className="numeric">{number(ratePath?.next_year_estimate, 2)} %</strong><small className="numeric">{nextYear}E</small></div>
          </div>
          <div className="brazilRateMilestones">
            <span><strong className="numeric">{signedBp(ratePath?.expected_change_to_current_year_bp)}</strong> innen årsslutt</span>
            <span><strong className="numeric">{signedBp(ratePath?.expected_change_to_next_year_bp)}</strong> til utgangen av {nextYear}</span>
          </div>
          <Sparkline points={metrics.selic?.series} />
          <small className="brazilDataDate">{dateLabel(metrics.selic?.date)} · {metrics.selic?.source || "Kilde ikke oppgitt"}</small>
          <p>{rateExpectationText(ratePath?.next_year_estimate, ratePath?.expected_change_to_next_year_bp, nextYear)}</p>
        </article>

        <article className="card brazilDriverCard">
          <div className="brazilDriverHeader">
            <span className="label">BRL / NOK</span>
            <span className={`brazilSignal ${summary?.drivers?.nav_fx?.tone ?? "neutral"}`}>{toneLabel(summary?.drivers?.nav_fx?.tone)}</span>
          </div>
          <div className="brazilDriverMainValue numeric">{number(metrics.brl_nok?.value, 4)}</div>
          <div className="brazilDriverMetric numeric">{signed(metrics.brl_nok?.change_1m_pct, 1)} % siste måned</div>
          <div className="brazilNavSensitivity">
            <span className="numeric">+10 % BRL</span>
            <strong className="numeric">{brlNavImpact10 == null ? "–" : `${signed(brlNavImpact10, 2)} kr NAV/OTEC`}</strong>
          </div>
          <Sparkline points={metrics.brl_nok?.series} />
          <small className="brazilDataDate">{dateLabel(metrics.brl_nok?.date)} · {metrics.brl_nok?.source || "Kilde ikke oppgitt"}</small>
          <p>{brlNavImpact1 == null ? financialText(summary?.drivers?.nav_fx?.summary) : `+1 % BRL tilsvarer om lag ${signed(brlNavImpact1, 2)} kr NAV per OTEC-aksje, alt annet likt.`}</p>
        </article>

        <article className="card brazilDriverCard">
          <div className="brazilDriverHeader">
            <span className="label">AKTIVITET</span>
            <span className={`brazilSignal ${summary?.drivers?.operations?.tone ?? "neutral"}`}>{toneLabel(summary?.drivers?.operations?.tone)}</span>
          </div>
          <div className="brazilActivityPair">
            <div><span>Økonomisk aktivitet</span><strong className="numeric">{signed(metrics.ibc_br?.value, 2)} %</strong></div>
            <div><span>Tjenester</span><strong className="numeric">{signed(metrics.ibc_services?.value, 2)} %</strong></div>
          </div>
          <Sparkline points={metrics.ibc_br?.series} />
          <small className="brazilDataDate">Aktivitet: {dateLabel(metrics.ibc_br?.date)} · Tjenester: {dateLabel(metrics.ibc_services?.date)}</small>
          <p>{financialText(summary?.drivers?.operations?.summary) || "Aktivitetssignalene viser etterspørselsbildet Bemobi opererer i."}</p>
        </article>
        <article className="card brazilDriverCard">
          <div className="brazilDriverHeader"><span className="label">INFLASJON (IPCA)</span></div>
          <div className="brazilDriverMainValue numeric">{number(metrics.ipca_12m?.value)} %</div>
          <div className="brazilDriverMetric">Siste 12 måneder · {nextYear}E: {number(data.focus?.values?.ipca?.[String(nextYear)]?.median)} %</div>
          <Sparkline points={metrics.ipca_12m?.series} />
          <small className="brazilDataDate">{dateLabel(metrics.ipca_12m?.date)} · {metrics.ipca_12m?.source || "Kilde ikke oppgitt"}</small>
          <p>{financialText(metrics.ipca_12m?.bemobi_impact) || "Inflasjon påvirker forventningene til fremtidige rentebeslutninger."}</p>
        </article>
      </section>

      <BrazilMarketCard />
      <BrazilFiscalCard />
      <BrazilTreasuryYieldCard />
      <BrazilParliamentCard />
      <FocusHistoryPanel data={data} currentYear={currentYear} nextYear={nextYear} />

      <section className="card brazilChangeCard">
        <div className="sectionHeading compactHeading">
          <div><span className="label">HVA HAR ENDRET SEG?</span><h2>Endringer i markedsforventningene siste måned</h2></div>
          <small className="numeric">{comparisonFocusDate ? `Sammenlignet med Focus ${dateLabel(comparisonFocusDate)}` : "Sammenlignet med siste komplette måling rundt 30 dager tidligere."}</small>
        </div>
        <p className="brazilChangeExplanation">
          For hvert prognoseår vises tidligere prognose → ny prognose (endring siste måned), basert på Brasils sentralbanks <a href="https://www.bcb.gov.br/en/publications/focusmarketreadout" target="_blank" rel="noopener noreferrer">Focus-undersøkelsen</a>. Endringene gjelder prognosene, ikke utviklingen fra dagens nivå. bp = basispunkter, pp = prosentpoeng.
        </p>
        <div className="brazilChangeLayout">
          <div className="brazilChangeTableWrap">
            <table className="brazilChangeTable">
              <thead><tr><th>Indikator</th><th>{currentYear}E</th><th>{nextYear}E</th></tr></thead>
              <tbody>
                <tr>
                  <td>Styringsrente</td>
                  <FocusChangeCell point={selicCurrent30d} unit="bp" positiveWhenLower={true} />
                  <FocusChangeCell point={selicNext30d} unit="bp" positiveWhenLower={true} />
                </tr>
                <tr>
                  <td>Prisvekst</td>
                  <FocusChangeCell point={ipcaCurrent30d} unit="bp" positiveWhenLower={true} />
                  <FocusChangeCell point={ipcaNext30d} unit="bp" positiveWhenLower={true} />
                </tr>
                <tr>
                  <td>BNP-vekst</td>
                  <FocusChangeCell point={gdpCurrent30d} unit="pp" positiveWhenLower={false} />
                  <FocusChangeCell point={gdpNext30d} unit="pp" positiveWhenLower={false} />
                </tr>
              </tbody>
            </table>
          </div>
          <div className="brazilChangeFx">
            <span>BRL/NOK · siste måned</span>
            <strong className={`numeric ${(metrics.brl_nok?.change_1m_pct ?? 0) > 0 ? "positive" : (metrics.brl_nok?.change_1m_pct ?? 0) < 0 ? "negative" : ""}`}>{signed(metrics.brl_nok?.change_1m_pct, 1)} %</strong>
          </div>
        </div>
        <p className="brazilChangeExplanation">
          <strong>Om <a href="https://www.bcb.gov.br/en/publications/focusmarketreadout" target="_blank" rel="noopener noreferrer">Focus-undersøkelsen</a>:</strong> Brasils sentralbank publiserer ukentlig en undersøkelse som sammenfatter markedsanalytikernes forventninger til blant annet styringsrente, inflasjon, BNP-vekst og valutakurs. Tallene viser medianen av markedsaktørenes prognoser, ikke sentralbankens egne forventninger.
        </p>
      </section>

      <section className="brazilResearchGrid brazilCalendarGrid">
      {data.latest_high_importance_release ? (
        <section className="card brazilLatestCompact">
          <div className="brazilLatestCompactTitle">
            <div><span className="label">SISTE VIKTIGE MAKROTALL</span><h2>{latestMacroLabel(data.latest_high_importance_release)}</h2></div>
            <span className="numeric">{dateLabel(data.latest_high_importance_release.date)}</span>
          </div>
          <div className="brazilLatestCompactValues">
            <div><span>Faktisk</span><strong className="numeric">{data.latest_high_importance_release.actual || "–"}</strong></div>
            <div><span>Forventet</span><strong className="numeric">{data.latest_high_importance_release.forecast || "–"}</strong></div>
            <div><span>Avvik</span><strong className="numeric">{data.latest_high_importance_release.surprise == null ? "–" : `${signed(data.latest_high_importance_release.surprise, 2)} pp`}</strong></div>
          </div>
          <p>{financialText(data.latest_high_importance_release.bemobi_impact) || "Ingen særskilt Bemobi-vurdering er knyttet til publiseringen."}</p>
        </section>
      ) : null}

      <section className="card brazilNextEventsCard">
        <div className="sectionHeading compactHeading">
          <div><span className="label">NESTE VIKTIGE HENDELSER</span><h2>Makrokalender</h2></div>
          <span className="brazilCalendarCount numeric">3 nærmeste</span>
        </div>
        <div className="brazilCompactEventList">
          {nextEvents.length ? nextEvents.map((event) => <CompactEvent event={event} key={`${event.date}-${event.name}`} />) : <p>Ingen kommende hendelser i perioden.</p>}
        </div>
      </section>

      </section>

      <section className="brazilDetailsStack">
        <details className="card brazilDetailBlock">
          <summary><span><span className="label">MARKEDSFORVENTNINGER</span><h2>Forventninger til rente, inflasjon, vekst og valuta</h2></span><span>Vis detaljer</span></summary>
          <div className="brazilDetailBody">
            <p>Medianforventningen blant banker, forvaltere og andre markedsaktører i Brasils sentralbanks ukentlige forventningsundersøkelse.</p>
            {currentFocusDate ? <p><small className="numeric">Focus {dateLabel(currentFocusDate)}{focusDates.publishedDate ? ` · Publisert ${dateLabel(focusDates.publishedDate)}` : ""}{focusDates.nextExpectedDate ? ` · Neste forventede publisering ${dateLabel(focusDates.nextExpectedDate)}` : ""}</small></p> : null}
            {data.focus?.focus_meta?.stale ? <p className="sourceWarn"><small>Obs: Ett eller flere tall er eldre enn tre uker. Se måledato for hver indikator.</small></p> : null}
            <FocusTable focus={data.focus?.values} year={currentYear} />
            <p><small>Kilde: {data.focus?.source_url ? <a href={data.focus.source_url} target="_blank" rel="noreferrer">Banco Central do Brasil – Focus-undersøkelsen</a> : "Banco Central do Brasil – Focus-undersøkelsen"}. Publiseringsdatoene er beregnet etter sentralbankens normale ukeplan; endringer kan forekomme.</small></p>
          </div>
        </details>

        <details className="card brazilDetailBlock">
          <summary><span><span className="label">ALLE INDIKATORER</span><h2>Makrodetaljer og historikk</h2></span><span>Vis detaljer</span></summary>
          <div className="brazilDetailMetricGrid">
            <MetricCard metric={metrics.brl_nok} />
            <MetricCard metric={metrics.selic} />
            <MetricCard metric={metrics.ipca_12m} />
            <MetricCard metric={metrics.ibc_br} />
            <MetricCard metric={metrics.ibc_services} />
          </div>
        </details>

        <details className="card brazilDetailBlock">
          <summary><span><span className="label">FULL MAKROKALENDER</span><h2>{calendar.length} kommende hendelser</h2></span><span>Vis detaljer</span></summary>
          <div className="brazilCompactEventList brazilFullCalendar">
            {calendar.map((event) => <CompactEvent event={event} key={`${event.date}-${event.name}`} />)}
          </div>
        </details>

        <details className="card brazilDetailBlock">
          <summary><span><span className="label">KILDER OG METODE</span><h2>Datagrunnlag</h2></span><span>Vis detaljer</span></summary>
          <div className="brazilDetailBody">
            <p>Styringsrente, inflasjon og aktivitetsserier hentes fra Brasils sentralbank. Markedsforventningene kommer fra sentralbankens ukentlige Focus-undersøkelse via BCB Olinda. Publiseringsdatoer hentes fra BCB/IBGE og BRL/NOK fra Norges Bank. Investing.com brukes bare som sekundær kilde for hendelseskonsensus og publiseringstid når dette finnes.</p>
            <p>Brasil-statusen er regelbasert og bruker tre transparente kanaler: rentebane, aktivitet og BRL/NOK. Den er ikke en AI-score. BRL-sensitiviteten bruker den samme Bemobi-komponenten som investor-NAV og viser isolert valutaeffekt, alt annet likt.</p>
            {bemobiNavShare != null ? <p>Bemobi utgjør nå omtrent <strong className="numeric">{number(bemobiNavShare, 1)} %</strong> av investor-NAV før andre samtidige markedsbevegelser.</p> : null}
            <div className="brazilSources">{(data.sources ?? []).map((source) => <span key={source.name}>{financialText(source.name)}</span>)}</div>
          </div>
        </details>
      </section>
    </div>
  );
}
