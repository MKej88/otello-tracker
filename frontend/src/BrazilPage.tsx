import { useMemo } from "react";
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
          <p>{financialText(summary?.drivers?.operations?.summary) || "Aktivitetssignalene viser etterspørselsbildet Bemobi opererer i."}</p>
        </article>
      </section>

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
