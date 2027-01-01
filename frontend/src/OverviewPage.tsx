import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { rangePosition, type MarketQuotePayload, type Quote } from "./marketQuoteModel";
import LoadingPlaceholder from "./LoadingPlaceholder";
import BemobiAfterOsloCard from "./BemobiAfterOsloCard";
import OverviewMarketStatus from "./OverviewMarketStatus";
import { usePollingResource } from "./usePollingResource";
import { cachedDateTimeFormatter, formatCompanyEventTitle, formatDate, formatInteger, formatNumber } from "./uiFormat";
import { usePageUpdate } from "./pageUpdateStatus";
import { medianDiscountPriceLine } from "./navMedianPrice";
import { navUpsideLine } from "./navUpside";
import { buildNextQuarterConsensus, MAIN_QUARTER_METRICS, type NextQuarterEstimate } from "./nextQuarterConsensus";
import "./overview-page.css";

const REFRESH_MS = 2 * 60 * 1000;
// The underlying source jobs for historical discounts, corporate events and
// buyback totals run less often than live price polling.
const SLOW_REFRESH_MS = 15 * 60 * 1000;
const EVENT_REFRESH_MS = 15 * 60 * 1000;

type Summary = {
  ready: boolean;
  otec_price?: number | null;
  brl_nok?: number | null;
  market_timestamps?: {
    brl_nok?: { source?: string | null; observed_at?: string | null };
  };
  brl_nok_insights?: {
    daily_pct?: number | null;
    month_pct?: number | null;
    nav_effect_1m_per_share_nok?: number | null;
    range_1y?: {
      low?: number | null;
      high?: number | null;
      position_pct?: number | null;
    };
  };
  bemobi_insights?: {
    price_brl?: number | null;
    daily_pct?: number | null;
    month_pct?: number | null;
    nav_effect_1m_per_share_nok?: number | null;
  };
};

type CurrentFxPayload = {
  ready?: boolean;
  current?: {
    brl_nok?: number | null;
    source?: string | null;
  url?: string | null;
    observed_at?: string | null;
    carried_forward?: boolean;
  };
};

type EstimatedNav = {
  ready: boolean;
  as_of_date?: string;
  calculated_at?: string | null;
  nav_per_share?: number | null;
  discount_pct?: number | null;
  economic_cash_mnok?: number | null;
  cash_bridge?: {
    report_date?: string | null;
    cash_per_share_nok?: number | null;
    change_since_report_mnok?: number | null;
  };
};

type BuybackProgramStatus = {
  program?: {
    cumulative_shares?: number | null;
    progress_pct?: number | null;
    vwap_nok?: string | number | null;
  };
  nav_effect?: {
    per_share_nok?: number | null;
  };
};

type DiscountHistory = {
  estimated?: {
    ready: boolean;
    statistics?: {
      median_discount_pct?: number | null;
    };
  };
};

type NewsEvent = {
  id: string | number;
  date: string;
  starts_at_utc?: string | null;
  time_status?: string;
  company: "Otello" | "Bemobi";
  title: string;
  category?: string | null;
  importance: "HIGH" | "MEDIUM" | "LOW";
  confirmed: boolean;
  source?: string | null;
  url?: string | null;
  quarter_preview?: QuarterPreview | null;
};

type QuarterPreview = {
  period: string;
  status?: string | null;
  estimates?: NextQuarterEstimate[];
};

type OverviewEventsPayload = {
  ready: boolean;
  events?: NewsEvent[];
  calendar?: CalendarEvent[];
};

type CalendarExpectation = {
  label?: string;
  source_url?: string;
  value?: number | null;
  unit?: string;
  event_consensus?: boolean;
  previous?: string | null;
  release_at_utc?: string | null;
};

type CalendarEvent = {
  scope?: "Norge" | "Brasil" | "USA";
  starts_at_utc?: string | null;
  date_status?: string;
  time_status?: string;
  source?: string;
  source_url?: string;
  date: string;
  name: string;
  kind: string;
  importance: string;
  expectation?: CalendarExpectation | null;
  market_expectations?: CalendarExpectation[];
};

type OverviewEvent = {
  id: string;
  date: string;
  startsAtUtc?: string | null;
  timeStatus?: string;
  title: string;
  typeBadge: string;
  scopeBadge: string;
  scopeClass: "bemobi" | "otello" | "brazil" | "norway" | "usa";
  eventKind: "company" | "macro";
  confirmed: boolean;
  source?: string | null;
  url?: string | null;
  importance: number;
  macroExpectation?: CalendarExpectation | null;
  marketExpectations?: CalendarExpectation[];
  quarterPreview?: QuarterPreview | null;
};

function ReportEventPreview({ event }: { event: OverviewEvent }) {
  if (event.scopeClass !== "bemobi" || event.typeBadge !== "Rapport") return null;
  const preview = event.quarterPreview;
  const matrix = buildNextQuarterConsensus(preview?.status === "PUBLIC_ESTIMATES_AVAILABLE" ? preview.estimates ?? [] : []);
  const derivedMargin = matrix.brokers.some((row) => row.values["ebitda_margin_pct:pct"]?.derived);
  const labels = ["Omsetning (netto)", "Justert EBITDA", "Justert nettoresultat", "Justert EBITDA-margin"];
  return (
    <section className="overviewEventPreview" aria-label="Viktigste Bemobi-estimater">
      {matrix.brokers.length > 0 ? <>
        <div className="overviewEventPreviewHeading">
          {preview?.period} estimater · {matrix.brokers.length === 1 ? matrix.brokers[0].broker : `Snitt av ${matrix.brokers.length} meglerhus`} · R$ mill.
        </div>
        <dl>
          {MAIN_QUARTER_METRICS.map((metric, index) => {
            const isMargin = metric === "ebitda_margin_pct";
            const average = matrix.averages[`${metric}:${isMargin ? "pct" : "mbrl"}`];
            return <div key={metric}>
              <dt>{labels[index]}{isMargin && derivedMargin ? " *" : ""}</dt>
              <dd className="numeric">{average?.value == null ? "–" : `${formatNumber(average.value, 1)}${isMargin ? " %" : ""}`}</dd>
            </div>;
          })}
        </dl>
        {derivedMargin && <span className="overviewEventPreviewHeading">* Margin beregnet fra samme meglerhusets EBITDA og omsetning.</span>}
      </> : <span className="overviewEventPreviewHeading">Venter på verifiserte kvartalsestimater.</span>}
      <a className="overviewConsensusLink" href="#konsensus">Gå til konsensus <span aria-hidden="true">→</span></a>
    </section>
  );
}

function finiteNumber(value: string | number | null | undefined): number | null {
  if (value == null || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function signed(value: number | null | undefined, digits: number, suffix: string): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return `${value > 0 ? "+" : ""}${formatNumber(value, digits)}${suffix}`;
}

function tone(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value) || value === 0) return "neutral";
  return value > 0 ? "positive" : "negative";
}

function updatedTimeLabel(value?: string | null) {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "—";
  return cachedDateTimeFormatter("nb-NO", {
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "Europe/Oslo",
  }).format(parsed);
}

function fxObservationTime(value?: string | null): string | null {
  if (!value) return null;
  const instant = new Date(value);
  if (Number.isNaN(instant.getTime())) return null;
  const date = cachedDateTimeFormatter("nb-NO", {
    timeZone: "Europe/Oslo",
    day: "2-digit",
    month: "2-digit",
  }).format(instant);
  const time = cachedDateTimeFormatter("nb-NO", {
    timeZone: "Europe/Oslo",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(instant);
  return `${date} kl. ${time}`;
}

function osloDateKey(now = new Date()) {
  const parts = cachedDateTimeFormatter("en-CA", {
    timeZone: "Europe/Oslo",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(now);
  const year = parts.find((part) => part.type === "year")?.value;
  const month = parts.find((part) => part.type === "month")?.value;
  const day = parts.find((part) => part.type === "day")?.value;
  return year && month && day ? `${year}-${month}-${day}` : null;
}

function eventDateLabel(input: string) {
  const date = new Date(`${input}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return formatDate(input);
  return cachedDateTimeFormatter("nb-NO", {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  }).format(date);
}

function daysUntil(input: string) {
  const today = osloDateKey();
  if (!today) return null;
  const current = new Date(`${today}T00:00:00Z`).getTime();
  const target = new Date(`${input}T00:00:00Z`).getTime();
  if (!Number.isFinite(current) || !Number.isFinite(target)) return null;
  return Math.round((target - current) / 86_400_000);
}

function countdownLabel(input: string) {
  const days = daysUntil(input);
  if (days == null) return "";
  if (days === 0) return "I dag";
  if (days === 1) return "I morgen";
  return days > 1 ? `Om ${days} dager` : "";
}

function norwayReleaseTime(value?: string | null) {
  if (!value) return null;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return null;
  return cachedDateTimeFormatter("nb-NO", {
    timeZone: "Europe/Oslo",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(parsed);
}

function expectationLabel(expectation?: CalendarExpectation | null) {
  if (!expectation?.event_consensus) return null;
  const value = finiteNumber(expectation.value);
  if (value == null) return null;
  const unit = expectation.unit ? ` ${expectation.unit}` : "";
  return `Konsensus ${formatNumber(value, 2)}${unit}`;
}

function eventMetaLabel(event: OverviewEvent, includeTime = true) {
  const time = norwayReleaseTime(event.startsAtUtc);
  return [
    event.confirmed ? "Bekreftet" : "Estimert",
    time ? (includeTime ? `Norsk tid ${event.timeStatus === "ESTIMATED" ? "ca. " : "kl. "}${time}` : null) : "Tidspunkt ikke publisert",
    expectationLabel(event.macroExpectation),
    event.macroExpectation?.previous != null ? `Forrige ${event.macroExpectation.previous}` : null,
  ].filter(Boolean).join(" · ");
}

function MarketExpectations({ event, details = false }: { event: OverviewEvent; details?: boolean }) {
  return event.marketExpectations?.map((item) => {
    const consensus = expectationLabel(item);
    if (!details && !consensus) return null;
    const previous = details && item.previous ? `Forrige ${item.previous}` : null;
    const values = [consensus, previous].filter(Boolean).join(" · ");
    return <small key={item.label}>
      {item.label} · {values}{details && item.source_url?.startsWith("https://") &&
        <> · <a href={item.source_url} target="_blank" rel="noopener noreferrer">Investing.com</a></>}
    </small>;
  });
}

function EventLink({ event }: { event: OverviewEvent }) {
  if (!event.url?.startsWith("https://")) return <strong>{event.title}</strong>;
  return <strong><a href={event.url} target="_blank" rel="noopener noreferrer"
    title={`Kilde: ${event.source}`} aria-label={`${event.title}, kilde: ${event.source}`}>{event.title}</a></strong>;
}

function macroTitle(event: CalendarEvent) {
  if (event.scope && event.scope !== "Brasil") return event.name;
  const labels: Record<string, string> = {
    copom: "Rentebeslutning fra sentralbanken (Copom)",
    services: "Aktivitet i tjenestenæringene",
    retail: "Omsetning i detaljhandelen",
    activity: "Samlet økonomisk aktivitet",
    labor: "Arbeidsledighet",
  };
  if (event.kind === "inflation") return `${event.name.includes("15") ? "Foreløpig prisvekst" : "Prisvekst"} (${event.name})`;
  if (event.kind === "gdp") return event.name.replace("BNP", "Økonomisk vekst (BNP)");
  return labels[event.kind] ?? event.name;
}

function companyEventType(category?: string | null) {
  const labels: Record<string, string> = {
    RESULTS: "Rapport",
    AGM: "Generalforsamling",
    CONFERENCE_CALL: "Presentasjon",
    DIVIDEND: "Utbytte",
    DISTRIBUTION: "Utdeling",
    JCP: "Utdeling",
    BUYBACK: "Tilbakekjøp",
    M_AND_A: "Transaksjon",
    CAPITAL: "Kapital",
    GUIDANCE: "Utsikter",
  };
  return labels[String(category ?? "").toUpperCase()] ?? "Selskap";
}

function upcomingEvents(payload: OverviewEventsPayload | null, today: string | null, now: number): OverviewEvent[] {
  if (!today) return [];
  const events: OverviewEvent[] = [];

  for (const event of payload?.events ?? []) {
    if (!event.date || event.date < today) continue;
    events.push({
      id: `company-${event.id}`,
      date: event.date,
      startsAtUtc: event.starts_at_utc,
      timeStatus: event.time_status,
      title: formatCompanyEventTitle(event.title, event.company),
      typeBadge: companyEventType(event.category),
      scopeBadge: event.company,
      scopeClass: event.company === "Bemobi" ? "bemobi" : "otello",
      eventKind: "company",
      confirmed: event.confirmed,
      source: event.source,
      url: event.url,
      quarterPreview: event.quarter_preview,
      importance: event.importance === "HIGH" ? 0 : event.importance === "MEDIUM" ? 1 : 2,
    });
  }

  for (const event of payload?.calendar ?? []) {
    if (!event.date || event.date < today) continue;
    if (["services", "retail", "activity"].includes(event.kind) && !event.importance.startsWith("Høy")) continue;
    events.push({
      id: `macro-${event.scope}-${event.date}-${event.kind}-${event.name}`,
      date: event.date,
      title: macroTitle(event),
      typeBadge: event.kind === "election" ? "Valg" : event.kind === "politics" ? "Politikk" : "Makro",
      scopeBadge: event.scope ?? "Brasil",
      scopeClass: event.scope === "Norge" ? "norway" : event.scope === "USA" ? "usa" : "brazil",
      startsAtUtc: event.starts_at_utc ?? event.expectation?.release_at_utc,
      timeStatus: event.time_status,
      source: event.source,
      url: event.source_url,
      eventKind: "macro",
      confirmed: event.date_status !== "estimated",
      importance: event.importance.startsWith("Høy") ? 0 : 1,
      macroExpectation: event.expectation,
      marketExpectations: event.market_expectations,
    });
  }

  const unique = new Map<string, OverviewEvent>();
  for (const event of events) {
    if (event.startsAtUtc && event.timeStatus !== "ESTIMATED" && Date.parse(event.startsAtUtc) <= now) continue;
    const key = [event.date, event.scopeBadge, event.title].join("|");
    if (!unique.has(key) || event.confirmed) unique.set(key, event);
  }
  return [...unique.values()].sort((a, b) =>
    a.date.localeCompare(b.date) ||
    (a.startsAtUtc ?? "").localeCompare(b.startsAtUtc ?? "") ||
    a.importance - b.importance || a.title.localeCompare(b.title, "nb"));
}

function useCalendarSize(events: OverviewEvent[]) {
  const grid = useRef<HTMLElement>(null);
  const [limit, setLimit] = useState(9);
  useLayoutEffect(() => {
    const nav = grid.current?.querySelector(".overviewNavRefreshInfo");
    const rows = grid.current?.querySelector(".overviewUpcomingRows");
    if (!nav || !rows) return;
    const measure = () => {
      if (window.innerWidth <= 1000) {
        setLimit(window.innerWidth < 600 ? 5 : 7);
        return;
      }
      // Measure the NAV content, not the stretched grid cell. Otherwise adding
      // rows increases the available space on every ResizeObserver callback.
      const updated = nav.previousElementSibling!;
      const stretch = parseFloat(getComputedStyle(updated).marginTop) || 0;
      const button = grid.current?.querySelector(".overviewUpcomingCard > button");
      const reserved = button ? button.getBoundingClientRect().height + 6 : 0;
      const available = nav.getBoundingClientRect().bottom - stretch - rows.getBoundingClientRect().top - reserved;
      let used = 0;
      let count = 1;
      for (const row of rows.children) {
        used += row.getBoundingClientRect().height;
        if (used > available) break;
        count++;
      }
      setLimit(Math.max(3, count));
    };
    const observer = new ResizeObserver(measure);
    observer.observe(nav);
    observer.observe(rows);
    observer.observe(nav.parentElement!);
    window.addEventListener("resize", measure);
    measure();
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, [events, limit]);
  return { grid, limit };
}

const eventBadgeTones: Readonly<Record<string, string>> = {
  Rapport: "report",
  Presentasjon: "report",
  Utbytte: "distribution",
  Utdeling: "distribution",
  Tilbakekjøp: "buyback",
  Politikk: "politics",
  Valg: "politics",
};

function EventBadges({ event }: { event: OverviewEvent }) {
  return (
    <span className="overviewEventBadges">
      <span className="overviewEventBadge type" data-event-tone={eventBadgeTones[event.typeBadge] ?? "neutral"}>
        {event.typeBadge}
      </span>
      <span className="overviewEventBadge" data-event-scope={event.scopeClass}>{event.scopeBadge}</span>
    </span>
  );
}

function CalendarRow({ event, details = false, hidden = false }: { event: OverviewEvent; details?: boolean; hidden?: boolean }) {
  const time = norwayReleaseTime(event.startsAtUtc);
  return <div className={hidden ? "overviewMeasureRow" : undefined}>
    <time dateTime={event.startsAtUtc ?? event.date} className="numeric">
      {eventDateLabel(event.date)} {details && event.date.slice(0, 4)} {time && <span>{event.timeStatus === "ESTIMATED" && "ca. "}{time}</span>}
    </time>
    <div>
      <EventLink event={event} />
      {details ? <small>{eventMetaLabel(event, false)}{event.source && ` · ${event.source}`}</small> :
        !event.confirmed && <small>Estimert</small>}
      <MarketExpectations event={event} details={details} />
    </div>
    <EventBadges event={event} />
    <ReportEventPreview event={event} />
  </div>;
}

function quotePrice(quote?: Quote) {
  if (quote?.last == null || !Number.isFinite(quote.last)) return "—";
  if (quote.currency === "BRL") return `R$${formatNumber(quote.last, 2)}`;
  if (quote.currency === "USD") return `$${formatNumber(quote.last, 2)}`;
  if (quote.currency === "NOK") return `${formatNumber(quote.last, 2)} kr`;
  return formatNumber(quote.last, 2);
}

function MarketTicker({ label, quote }: { label: string; quote?: Quote }) {
  return (
    <div className="overviewTickerItem">
      <span>{label}</span>
      <strong className="numeric">{quotePrice(quote)}</strong>
      <b className={`numeric ${tone(quote?.changes?.daily_pct)}`}>{signed(quote?.changes?.daily_pct, 1, " %")}</b>
    </div>
  );
}

function OverviewRange({
  current,
  low,
  high,
  digits,
  prefix = "",
}: {
  current?: number | null;
  low?: number | null;
  high?: number | null;
  digits: number;
  prefix?: string;
}) {
  const position = rangePosition(current, low, high);
  const available = low != null
    && high != null
    && Number.isFinite(low)
    && Number.isFinite(high)
    && high >= low;
  if (!available) return null;
  return (
    <div className="overviewRange52">
      <div className="overviewRange52Header">
        <span>52 uker</span>
        <small className="numeric">{position == null ? "" : `${formatNumber(position, 0)} % opp i intervallet`}</small>
      </div>
      <div className="overviewRange52Scale">
        <span className="numeric">{prefix}{formatNumber(low, digits)}</span>
        <div className="overviewRange52Track" aria-hidden="true">
          {position != null ? <i style={{ left: `${position}%` }} /> : null}
        </div>
        <span className="numeric">{prefix}{formatNumber(high, digits)}</span>
      </div>
    </div>
  );
}

export default function OverviewPage() {
  const { data: summary } = usePollingResource<Summary>(
    "/api/dashboard/summary",
    REFRESH_MS,
    true,
  );
  // Fetch spot independently: the NAV summary deliberately records the FX
  // observation used in its last dated calculation, not the newest market tick.
  const { data: latestFx } = usePollingResource<CurrentFxPayload>(
    "/api/fx/dashboard",
    REFRESH_MS,
    true,
  );
  const { data: nav, refreshFailed: navRefreshFailed } = usePollingResource<EstimatedNav>(
    "/api/dashboard/economic",
    REFRESH_MS,
    true,
  );
  const { data: buybackStatus } = usePollingResource<BuybackProgramStatus>(
    "/api/buybacks/overview-status",
    SLOW_REFRESH_MS,
    true,
  );
  const { data: history } = usePollingResource<DiscountHistory>(
    "/api/dashboard/discount-history?days=365&max_points=72",
    SLOW_REFRESH_MS,
    true,
  );
  const { data: quotes, refreshFailed: quotesRefreshFailed } = usePollingResource<MarketQuotePayload>(
    "/api/market/quotes",
    REFRESH_MS,
    true,
  );
  const { data: overviewEvents } = usePollingResource<OverviewEventsPayload>(
    "/api/overview/events",
    EVENT_REFRESH_MS,
    true,
  );
  usePageUpdate(nav?.calculated_at ?? nav?.as_of_date, "intraday");


  const candidateFxTime = fxObservationTime(latestFx?.current?.observed_at);
  const fxSpot = latestFx?.ready
    && latestFx.current?.source === "EXCHANGERATE_DEV"
    && latestFx.current.observed_at
    && candidateFxTime
    && finiteNumber(latestFx.current.brl_nok) != null
    ? latestFx.current
    : null;
  const currentFxTime = fxSpot ? candidateFxTime : null;
  const navFxTime = fxObservationTime(summary?.market_timestamps?.brl_nok?.observed_at);
  const shownBrlNok = fxSpot?.brl_nok ?? summary?.brl_nok;

  const brl = summary?.brl_nok_insights;
  const bemobi = summary?.bemobi_insights;
  const buybackProgram = buybackStatus?.program;
  const buybackNavEffect = buybackStatus?.nav_effect?.per_share_nok;
  const programVwap = finiteNumber(buybackProgram?.vwap_nok);
  const cashBridge = nav?.cash_bridge;
  const discountMedian = history?.estimated?.statistics?.median_discount_pct;
  const discountSpread = nav?.discount_pct != null && discountMedian != null
    ? nav.discount_pct - discountMedian
    : null;
  const medianPriceLine = nav?.ready && history?.estimated?.ready
    ? medianDiscountPriceLine(nav.nav_per_share, discountMedian, summary?.otec_price, formatNumber)
    : null;
  const navUpside = nav?.ready && summary?.ready
    ? navUpsideLine(nav.nav_per_share, summary.otec_price, formatNumber)
    : null;
  const today = osloDateKey();
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, []);
  const events = useMemo(() => upcomingEvents(overviewEvents, today, now), [overviewEvents, today, now]);
  const { grid, limit } = useCalendarSize(events);
  const calendar = useRef<HTMLDialogElement>(null);
  const [showAll, setShowAll] = useState(false);
  const nextEvent = events[0];
  const nextEventMeta = nextEvent ? eventMetaLabel(nextEvent) : null;
  const otecVolumeRelative = quotes?.symbols?.OTEC?.volume?.relative_3m;

  return (
    <div className="investorPage overviewV3">
      <section ref={grid} className="overviewHeroGrid">
        <article className="card cardPrimary overviewNavCard overviewNavCardV3">
          <span className="label">ESTIMERT NAV</span>
          <h2 className="numeric">
            {nav?.ready ? `${formatNumber(nav.nav_per_share, 2)} kr`
              : nav != null || navRefreshFailed ? <span role="status">Utilgjengelig</span>
              : <LoadingPlaceholder variant="number" label="Laster estimert NAV" />}
          </h2>
          <div className="overviewNavSnapshot">
            <div className="cardSecondary"><span>OTEC</span><strong className="numeric">{summary?.otec_price == null ? "—" : `${formatNumber(summary.otec_price, 2)} kr`}</strong></div>
            <div className="cardSecondary"><span>Rabatt</span><strong className="numeric">{nav?.discount_pct == null ? "—" : `${formatNumber(nav.discount_pct, 1)} %`}</strong></div>
            <div className="cardSecondary"><span>1 års median</span><strong className="numeric">{discountMedian == null ? "—" : `${formatNumber(discountMedian, 1)} %`}</strong></div>
          </div>
          <dl className="overviewNavUpside">
            <dt>Oppside til NAV</dt>
            <dd className="numeric">{navUpside ?? "—"}</dd>
          </dl>
          <div className="overviewDiscountContext">
            {discountSpread == null
              ? "Historisk rabatt sammenlignes når data er tilgjengelige."
              : discountSpread >= 0
                ? `Rabatten er ${formatNumber(discountSpread, 1)} pp bredere enn 1-årsmedianen.`
                : `Rabatten er ${formatNumber(Math.abs(discountSpread), 1)} pp smalere enn 1-årsmedianen.`}
            {medianPriceLine != null ? <div className="numeric">{medianPriceLine}</div> : null}
          </div>
          <small className="overviewUpdated numeric">NAV sist beregnet {updatedTimeLabel(nav?.calculated_at)}</small>
          <div className="overviewNavRefreshInfo" role="note" aria-label="Hvor ofte NAV og kursene oppdateres">
            <strong>Kurser og oppdatering</strong>
            <OverviewMarketStatus refreshMs={REFRESH_MS} />
            <p>NAV beregnes normalt hvert 30. minutt med siste tilgjengelige data.</p>
            <p><b>Aksjekurser:</b> Otello og Bemobi vises med forsinkede kurser (normalt ca. 15 minutter).</p>
            {fxSpot && currentFxTime ? (
              <p><b>BRL/NOK:</b> {formatNumber(fxSpot.brl_nok!, 4)} · Oppdatert {currentFxTime}.{fxSpot.carried_forward ? " Kursen er videreført fra siste registrerte handel." : ""}</p>
            ) : summary?.market_timestamps?.brl_nok?.source === "EXCHANGERATE_DEV" ? (
              <p><b>BRL/NOK:</b> {summary?.brl_nok == null ? "—" : formatNumber(summary.brl_nok, 4)} · {navFxTime ? `Sist oppdatert ${navFxTime}` : "Siste NAV-grunnlag"} (nyere markedskurs ikke tilgjengelig).</p>
            ) : (
              <p><b>BRL/NOK:</b> {summary?.brl_nok == null ? "—" : formatNumber(summary.brl_nok, 4)} · Norges Banks referansekurs (bankdager).</p>
            )}
          </div>
        </article>

        <article className="card cardPrimary overviewUpcomingCard overviewUpcomingCardV3">
          <div className="overviewUpcomingHeader">
            <div><span className="label">NESTE VIKTIGE DATOER</span><h2>Dette bør du følge med på</h2></div>
          </div>
          {nextEvent ? (
            <>
              <div className="overviewNextEvent">
                <div className="overviewNextEventDate">
                  <strong className="numeric">{eventDateLabel(nextEvent.date)}</strong>
                  <span className="numeric">{countdownLabel(nextEvent.date)}</span>
                </div>
                <div className="overviewNextEventMain">
                  <div>
                    <EventLink event={nextEvent} />
                    <EventBadges event={nextEvent} />
                  </div>
                  {nextEventMeta ? <small>{nextEventMeta}{nextEvent.source && ` · ${nextEvent.source}`}</small> : null}
                  <MarketExpectations event={nextEvent} details />
                  <ReportEventPreview event={nextEvent} />
                </div>
              </div>
              {events.length > 1 && (
                <div className="overviewUpcomingRows">
                  {events.slice(1, limit + 1).map((event, index) => <CalendarRow key={event.id} event={event} hidden={index + 1 >= limit} />)}
                </div>
              )}
              {events.length > limit && (
                <button className="overviewShowAll" onClick={() => { setShowAll(true); calendar.current?.showModal(); }}>
                  Vis alle hendelser ({events.length})
                </button>
              )}
              <dialog ref={calendar} onClose={() => setShowAll(false)} className="overviewCalendarDialog" aria-label="Alle hendelser">
                <div className="overviewDialogHeader"><h2>Alle hendelser · norsk tid</h2>
                  <button className="overviewShowAll" onClick={() => calendar.current?.close()}>Lukk</button>
                </div>
                <div className="overviewUpcomingRows">
                  {showAll && events.map((event) => <CalendarRow key={event.id} event={event} details />)}
                </div>
              </dialog>
            </>
          ) : (
            <div className="overviewUpcomingEmpty">Ingen kommende selskaps- eller makrohendelser med høy relevans er registrert.</div>
          )}
        </article>
      </section>

      <BemobiAfterOsloCard />

      <section className="overviewSection">
        <div className="overviewSectionHeading">
          <div><span className="label">HVA DRIVER NAV NÅ?</span><h2>De viktigste verdidriverne</h2></div>
          <small>Siste måned for markedsdriverne · akkumulert effekt for tilbakekjøp.</small>
        </div>
        <div className="overviewDriverGrid">
          <article className="card cardStandard overviewDriverCard">
            <span className="label">BEMOBI</span>
            <strong className="numeric">{signed(bemobi?.month_pct, 1, " % siste måned")}</strong>
            <div className={`overviewDriverEffect ${tone(bemobi?.nav_effect_1m_per_share_nok)} numeric`}>
              {signed(bemobi?.nav_effect_1m_per_share_nok, 2, " kr NAV/aksje")}
            </div>
            <small className="numeric">BMOB3 {bemobi?.price_brl == null ? "—" : `R$${formatNumber(bemobi.price_brl, 2)}`}</small>
          <OverviewRange
            current={quotes?.symbols?.BMOB3?.last ?? bemobi?.price_brl}
            low={quotes?.symbols?.BMOB3?.range_52w?.low}
            high={quotes?.symbols?.BMOB3?.range_52w?.high}
            digits={2}
            prefix="R$"
          />
          </article>

          <article className="card cardStandard overviewDriverCard">
            <span className="label">BRL/NOK</span>
            <strong className="numeric">{signed(brl?.month_pct, 1, " % siste måned")}</strong>
            <div className={`overviewDriverEffect ${tone(brl?.nav_effect_1m_per_share_nok)} numeric`}>
              {signed(brl?.nav_effect_1m_per_share_nok, 2, " kr NAV/aksje")}
            </div>
            <small className="numeric">Dagens kurs {shownBrlNok == null ? "—" : formatNumber(shownBrlNok, 4)}</small>
          <OverviewRange
            current={shownBrlNok}
            low={brl?.range_1y?.low}
            high={brl?.range_1y?.high}
            digits={4}
          />
          </article>

          <article className="card cardStandard overviewDriverCard">
            <span className="label">TILBAKEKJØP</span>
            <strong className="numeric">{buybackProgram?.cumulative_shares == null ? "—" : `${formatInteger(buybackProgram.cumulative_shares)} aksjer kjøpt`}</strong>
            <div className={`overviewDriverEffect ${tone(buybackNavEffect)} numeric`}>
              {signed(buybackNavEffect, 2, " kr netto NAV/aksje")}
            </div>
            <small className="numeric">{buybackProgram?.progress_pct == null ? "—" : `${formatNumber(buybackProgram.progress_pct, 1)} % av programmet gjennomført`}</small>
          </article>
        </div>
      </section>

      <section className="overviewSection">
        <div className="overviewSectionHeading">
          <div><span className="label">KAPITAL</span><h2>Cash og tilbakekjøp</h2></div>
        </div>
        <div className="overviewCapitalGrid">
          <article className="card cardStandard overviewCapitalCard">
            <span className="label">CASH</span>
            <strong className="overviewCapitalValue numeric">{nav?.economic_cash_mnok == null ? "—" : `${formatNumber(nav.economic_cash_mnok, 1)} mill. kr`}</strong>
            <span className="numeric">{cashBridge?.cash_per_share_nok == null ? "—" : `${formatNumber(cashBridge.cash_per_share_nok, 2)} kr / OTEC-aksje`}</span>
            <div className="overviewCapitalMeta">
              <span>Endring siden siste rapport</span>
              <strong className={`numeric ${tone(cashBridge?.change_since_report_mnok)}`}>{signed(cashBridge?.change_since_report_mnok, 1, " mill. kr")}</strong>
            </div>
            <a className="overviewDeepLink" href="#cash">Se cash og kapitalallokering →</a>
          </article>

          <article className="card cardStandard overviewCapitalCard">
            <span className="label">TILBAKEKJØP</span>
            <strong className="overviewCapitalValue numeric">{buybackProgram?.progress_pct == null ? "—" : `${formatNumber(buybackProgram.progress_pct, 1)} % gjennomført`}</strong>
            <span className="numeric">{buybackProgram?.cumulative_shares == null ? "—" : `${formatInteger(buybackProgram.cumulative_shares)} aksjer kjøpt`}</span>
            <div className="overviewCapitalMeta overviewCapitalMetaTwo">
              <div><span>Snittpris</span><strong className="numeric">{programVwap == null ? "—" : `${formatNumber(programVwap, 2)} kr`}</strong></div>
              <div><span>Netto NAV-effekt</span><strong className={`numeric ${tone(buybackNavEffect)}`}>{signed(buybackNavEffect, 2, " kr/aksje")}</strong></div>
            </div>
            <a className="overviewDeepLink" href="#tilbakekjop">Se tilbakekjøpsprogram →</a>
          </article>
        </div>
      </section>

      <section className="card cardStandard overviewMarketStrip">
        <div className="overviewMarketStripHeader">
          <span className="label">MARKED</span>
          {quotesRefreshFailed ? <small>Viser siste gode markedsdata</small> : null}
        </div>
        <div className="overviewTickerGrid">
          <MarketTicker label="OTEC" quote={quotes?.symbols?.OTEC} />
          <MarketTicker label="BMOB3" quote={quotes?.symbols?.BMOB3} />
          <div className="overviewTickerItem">
            <span>BRL/NOK</span>
            <strong className="numeric">{shownBrlNok == null ? "—" : formatNumber(shownBrlNok, 4)}</strong>
            <b className={`numeric ${tone(brl?.daily_pct)}`}>{signed(brl?.daily_pct, 1, " %")}</b>
          </div>
          <MarketTicker label="LIF" quote={quotes?.symbols?.LIF} />
        </div>
        {otecVolumeRelative != null && Number.isFinite(otecVolumeRelative) && otecVolumeRelative >= 1.5 ? (
          <small className="overviewVolumeAlert numeric">OTEC-volum siste handelsdag: {formatNumber(otecVolumeRelative, 1)}× 3-månederssnitt.</small>
        ) : null}
      </section>
    </div>
  );
}
