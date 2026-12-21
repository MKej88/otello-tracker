import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import LoadingPlaceholder from "./LoadingPlaceholder";

import {
  analyzeFxDrivers,
  movementText,
  roundedContributions,
} from "./fxDriverAnalysis";
import { usePollingResource } from "./usePollingResource";
import { usePageUpdate } from "./pageUpdateStatus";
import { displayedFxMovement, fxStatusLabel, waitingForOsloClose, type BemobiAfterOslo } from "./bemobiAfterOsloModel";
import { fxDistribution, fxExposurePerRate, fxScenario, fxHistoricalInsight } from "./fxInvestorModel";
import FxMacroCard from "./FxMacroCard";
import BemobiOperationalFxCard from "./BemobiOperationalFxCard";
import "./fx-page.css";

const REFRESH_MS = 10 * 60 * 1000;
const MILLION = 1_000_000;

type RangeKey = "1W" | "1M" | "3M" | "6M" | "YTD" | "1Y" | "3Y" | "5Y";
type FxPoint = {
  date: string;
  brl_nok: number;
  usd_nok?: number | null;
  usd_brl?: number | null;
};
type PeriodSnapshot = {
  reference_date?: string | null;
  brl_nok_pct?: number | null;
  usd_nok_pct?: number | null;
  usd_brl_pct?: number | null;
};
type FxPayload = {
  ready: boolean;
  as_of_date?: string;
  current?: {
    brl_nok?: number | null;
    usd_nok?: number | null;
    usd_brl?: number | null;
    source?: string | null;
    observed_at?: string | null;
    age_minutes?: number | null;
    carried_forward?: boolean;
  };
  periods?: Record<string, PeriodSnapshot>;
  range_1y?: {
    low?: number | null;
    high?: number | null;
    average?: number | null;
    percentile?: number | null;
  };
  series?: FxPoint[];
  sources?: Array<{ code: string; name: string; url?: string | null }>;
  method_note?: string;
};
type SummaryPayload = {
  ready?: boolean;
  as_of_date?: string | null;
  brl_nok?: number | null;
  market_timestamps?: {
    brl_nok?: { source?: string | null; observed_at?: string | null };
  };
  bmob3_price?: number | null;
  bemobi_shares?: number | null;
  bemobi_value_mnok?: number | null;
  shares_outstanding?: number | null;
  brl_nok_insights?: {
    daily_pct?: number | null;
    month_pct?: number | null;
    nav_effect_1m_per_share_nok?: number | null;
    range_1y?: {
      low?: number | null;
      high?: number | null;
      position_pct?: number | null;
    };
  } | null;
  bemobi_insights?: {
    price_brl?: number | null;
    holding_shares?: number | null;
    ownership_pct?: number | null;
  } | null;
};
type LinePoint = { date: string; value: number };

const ranges: RangeKey[] = ["1W", "1M", "3M", "6M", "YTD", "1Y", "3Y", "5Y"];

function finite(value: number | null | undefined): value is number {
  return value != null && Number.isFinite(value);
}

function number(value: number | null | undefined, digits = 2) {
  if (!finite(value)) return "–";
  return value.toLocaleString("nb-NO", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function signedPct(value: number | null | undefined, digits = 1) {
  if (!finite(value)) return "–";
  return `${value > 0 ? "+" : ""}${number(value, digits)} %`;
}

function signedNok(value: number | null | undefined, digits = 2) {
  if (!finite(value)) return "–";
  return `${value > 0 ? "+" : ""}${number(value, digits)} kr`;
}

function dateLabel(value?: string | null) {
  if (!value) return "–";
  const [year, month, day] = value.slice(0, 10).split("-");
  return year && month && day ? `${day}.${month}.${year}` : value;
}

function cutoffDate(endDate: string, range: RangeKey) {
  const end = new Date(`${endDate}T12:00:00Z`);
  if (range === "YTD") return `${endDate.slice(0, 4)}-01-01`;
  const days = range === "1W" ? 7 : range === "1M" ? 31 : range === "3M" ? 93 : range === "6M" ? 183 : range === "1Y" ? 366 : range === "3Y" ? 1096 : 1830;
  end.setUTCDate(end.getUTCDate() - days);
  return end.toISOString().slice(0, 10);
}

function periodSeries(series: FxPoint[], range: RangeKey, endDate: string) {
  const cutoff = cutoffDate(endDate, range);
  return series.filter((point) => point.date >= cutoff && point.date <= endDate && finite(point.brl_nok) && point.brl_nok > 0);
}

function pctChange(current?: number | null, reference?: number | null) {
  if (!finite(current) || !finite(reference) || reference === 0) return null;
  return (current / reference - 1) * 100;
}

function movingAverage(series: FxPoint[], window: number): LinePoint[] {
  if (series.length < window) return [];
  const result: LinePoint[] = [];
  let sum = 0;
  for (let index = 0; index < series.length; index += 1) {
    sum += series[index].brl_nok;
    if (index >= window) sum -= series[index - window].brl_nok;
    if (index >= window - 1) {
      result.push({ date: series[index].date, value: sum / window });
    }
  }
  return result;
}

function latestAverage(series: LinePoint[]) {
  return series.length ? series[series.length - 1].value : null;
}

function rangeStats(points: FxPoint[]) {
  const values = points.map((point) => point.brl_nok).filter(finite);
  if (!values.length) return { low: null, high: null, average: null, percentile: null };
  const current = values[values.length - 1];
  const low = Math.min(...values);
  const high = Math.max(...values);
  const average = values.reduce((sum, value) => sum + value, 0) / values.length;
  const percentile = values.filter((value) => value <= current).length / values.length * 100;
  return { low, high, average, percentile };
}

function chartPath(
  points: LinePoint[],
  domainDates: string[],
  min: number,
  max: number,
  width: number,
  height: number,
  padX: number,
  padY: number,
) {
  if (points.length < 2 || domainDates.length < 2) return "";
  const span = Math.max(max - min, 0.000001);
  const datePositions = new Map(domainDates.map((day, index) => [day, index]));
  return points.flatMap((point, index) => {
    const domainIndex = datePositions.get(point.date);
    if (domainIndex == null) return [];
    const x = padX + domainIndex / (domainDates.length - 1) * (width - padX * 2);
    const y = padY + (max - point.value) / span * (height - padY * 2);
    return [`${index === 0 ? "M" : "L"}${x.toFixed(2)},${y.toFixed(2)}`];
  }).join(" ");
}

function nearestLineByDate(series: LinePoint[], dates: string[]) {
  const lookup = new Map(series.map((point) => [point.date, point.value]));
  return dates.flatMap((date) => {
    const value = lookup.get(date);
    return finite(value) ? [{ date, value }] : [];
  });
}

function FxChart({ ma50All, ma200All, series, range, mode, exposure, showReferences, median }: {
  ma50All: LinePoint[]; ma200All: LinePoint[];
  series: FxPoint[]; range: RangeKey; mode: "rate" | "nav"; exposure: number | null; showReferences: boolean; median: number | null;
}) {
  const endDate = series[series.length - 1]?.date;
  const filtered = useMemo(
    () => endDate ? periodSeries(series, range, endDate) : [],
    [series, range, endDate],
  );
  const chartContainer = useRef<HTMLDivElement>(null);
  const [chartWidth, setChartWidth] = useState(1000);
  const hasHistory = filtered.length >= 2 && (mode === "rate" || exposure != null);

  // Match SVG coordinates to the available width so chart labels remain
  // readable on mobile rather than shrinking a 1000px viewBox.
  useLayoutEffect(() => {
    if (!hasHistory || !chartContainer.current) return;
    const container = chartContainer.current;
    const measure = () => {
      const next = Math.max(240, Math.round(container.getBoundingClientRect().width));
      setChartWidth((previous) => previous === next ? previous : next);
    };
    measure();
    if (typeof ResizeObserver !== "undefined") {
      const observer = new ResizeObserver(measure);
      observer.observe(container);
      return () => observer.disconnect();
    }
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [hasHistory]);

  if (!hasHistory) return <div className="fxChartEmpty">{mode === "nav" && exposure == null ? "Bemobi-eksponering mangler" : "Ikke nok historikk i valgt periode"}</div>;

  const dates = filtered.map((point) => point.date);
  const base = filtered[0].brl_nok;
  const transform = (value: number) => mode === "rate" ? value : (value - base) * (exposure ?? 0);
  const spotLine = filtered.map((point) => ({ date: point.date, value: transform(point.brl_nok) }));
  const ma50 = showReferences && mode === "rate" ? nearestLineByDate(ma50All, dates) : [];
  const ma200 = showReferences && mode === "rate" ? nearestLineByDate(ma200All, dates) : [];
  const reference = showReferences && mode === "rate" ? median : mode === "nav" ? 0 : null;
  const allValues = [
    ...spotLine.map((point) => point.value),
    ...ma50.map((point) => point.value),
    ...ma200.map((point) => point.value),
    ...(reference == null ? [] : [reference]),
  ];
  const minRaw = Math.min(...allValues);
  const maxRaw = Math.max(...allValues);
  const padding = Math.max((maxRaw - minRaw) * 0.12, 0.015);
  const min = minRaw - padding;
  const max = maxRaw + padding;
  const width = chartWidth;
  const height = width < 620 ? 270 : 330;
  const padX = width < 620 ? 54 : 62;
  const padY = 24;
  const grid = Array.from({ length: 5 }, (_, index) => max - index / 4 * (max - min));
  const labelIndices = [...new Set([0, Math.round((filtered.length - 1) / 2), filtered.length - 1])];

  return (
    <div className="fxChartWrap" ref={chartContainer}>
      <svg className="fxChart" role="img" viewBox={`0 0 ${width} ${height}`} aria-label={`${mode === "rate" ? "BRL/NOK" : "Isolert valutaeffekt per OTEC-aksje"} ${range}`}>
        {grid.map((value) => {
          const y = padY + (max - value) / (max - min) * (height - padY * 2);
          return (
            <g key={value}>
              <line className="fxGridLine" x1={padX} x2={width - padX} y1={y} y2={y} />
              <text className="fxAxisLabel" x={padX - 10} y={y + 4} textAnchor="end">{number(value, 2)}{mode === "nav" ? " kr" : ""}</text>
            </g>
          );
        })}
        {reference != null && <line className="fxChartReference" x1={padX} x2={width - padX} y1={padY + (max - reference) / (max - min) * (height - padY * 2)} y2={padY + (max - reference) / (max - min) * (height - padY * 2)} />}
        <path className="fxLine fxLineSpot" d={chartPath(spotLine, dates, min, max, width, height, padX, padY)} />
        {ma50.length > 1 ? <path className="fxLine fxLineMa50" d={chartPath(ma50, dates, min, max, width, height, padX, padY)} /> : null}
        {ma200.length > 1 ? <path className="fxLine fxLineMa200" d={chartPath(ma200, dates, min, max, width, height, padX, padY)} /> : null}
        {labelIndices.map((index) => {
          const point = filtered[index];
          const x = padX + index / (filtered.length - 1) * (width - padX * 2);
          return <text className="fxAxisLabel" key={`${point.date}-${index}`} x={x} y={height - 4} textAnchor={index === 0 ? "start" : index === filtered.length - 1 ? "end" : "middle"}>{dateLabel(point.date).slice(0, 5)}</text>;
        })}
      </svg>
      <div className="fxLegend" aria-hidden="true">
        <span><i className="spot" />{mode === "rate" ? "BRL/NOK" : "Valutaeffekt / OTEC"}</span>
        {ma50.length > 1 && <span><i className="ma50" />50 dager</span>}
        {ma200.length > 1 && <span><i className="ma200" />200 dager</span>}
        {reference != null && <span><i className="reference" />{mode === "rate" ? "1-årsmedian ved siste dagskurs" : "Periodestart"}</span>}
      </div>
    </div>
  );
}

function DriverRow({ label, value, explanation, scale }: { label: string; value: number; explanation: string; scale: number }) {
  const tone = finite(value) && value !== 0 ? (value > 0 ? "positive" : "negative") : "neutral";
  return (
    <div className="fxDriverRow">
      <div><strong>{label}</strong><span>{explanation}</span></div>
      <div className="fxDriverBar" aria-hidden="true"><i style={{left: `${value < 0 ? 50 - Math.abs(value) / scale * 50 : 50}%`, width: `${Math.abs(value) / scale * 50}%`}} className={tone} /></div>
      <strong className={`numeric ${tone}`}>{signedPct(value).replace(/%/g, "pp")}</strong>
    </div>
  );
}

export default function FxPage() {
  const { data: fx, refreshFailed: fxRefreshFailed } = usePollingResource<FxPayload>(
    "/api/fx/dashboard",
    REFRESH_MS,
    true,
  );
  const { data: summary, refreshFailed: summaryRefreshFailed } = usePollingResource<SummaryPayload>(
    "/api/dashboard/summary",
    REFRESH_MS,
    true,
  );
  const { data: afterOslo, refreshFailed: afterOsloFailed } = usePollingResource<BemobiAfterOslo>(
    "/api/market/bemobi-after-oslo", 2 * 60 * 1000,
  );
  const [, setOpenBoundaryTick] = useState(0);
  useEffect(() => {
    const remaining = Date.parse(afterOslo?.next_oslo_open_at ?? "") - Date.now();
    if (!Number.isFinite(remaining) || remaining <= 0) return;
    const timer = window.setTimeout(() => setOpenBoundaryTick(value => value + 1), remaining);
    return () => window.clearTimeout(timer);
  }, [afterOslo?.next_oslo_open_at]);
  const waitingOslo = waitingForOsloClose(afterOslo);
  const osloFx = waitingOslo ? null : displayedFxMovement(afterOslo, afterOsloFailed);
  usePageUpdate(fx?.as_of_date, "daily");
  const [range, setRange] = useState<RangeKey>("1Y");
  const [chartMode, setChartMode] = useState<"rate" | "nav">("rate");
  const [showReferences, setShowReferences] = useState(true);
  const [scenarioPct, setScenarioPct] = useState(0);
  const [driverPeriod, setDriverPeriod] = useState<"d1" | "m1" | "ytd" | "y1">("m1");

  const series = useMemo(() => (fx?.series ?? []).filter(point => finite(point.brl_nok) && point.brl_nok > 0).sort((a, b) => a.date.localeCompare(b.date)), [fx?.series]);
  const ma50All = useMemo(() => movingAverage(series, 50), [series]);
  const ma200All = useMemo(() => movingAverage(series, 200), [series]);

  if (!fx && !fxRefreshFailed) {
    return <LoadingPlaceholder className="loadingPlaceholderPage" label="Henter valutadata" />;
  }
  if (!fx?.ready) {
    return (
      <section className="card fxError">
        <span className="label">BRL/NOK</span>
        <strong>Kunne ikke bygge valutasiden</strong>
        <p>BRL/NOK-historikken er ikke tilgjengelig i datagrunnlaget ennå.</p>
      </section>
    );
  }

  const summaryFx = summary?.market_timestamps?.brl_nok;
  const indicativeSpot = fx.current?.source === "EXCHANGERATE_DEV" && finite(fx.current.brl_nok)
    ? fx.current
    : summaryFx?.source === "EXCHANGERATE_DEV" && finite(summary?.brl_nok)
      ? { brl_nok: summary.brl_nok, observed_at: summaryFx.observed_at }
      : null;
  const isIndicativeSpot = indicativeSpot != null;
  const spot = indicativeSpot?.brl_nok ?? fx.current?.brl_nok ?? summary?.brl_nok;
  const fxObservedAt = indicativeSpot?.observed_at;
  const fxObservedLabel = fxObservedAt && Number.isFinite(Date.parse(fxObservedAt))
    ? new Date(fxObservedAt).toLocaleString("nb-NO", { timeZone: "Europe/Oslo", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })
    : null;
  const bmob3 = summary?.bemobi_insights?.price_brl ?? summary?.bmob3_price;
  const holdingShares = summary?.bemobi_insights?.holding_shares ?? summary?.bemobi_shares;
  const ownershipPct = summary?.bemobi_insights?.ownership_pct;
  const sharesOutstanding = summary?.shares_outstanding;
  const exposure = summaryRefreshFailed ? null : fxExposurePerRate(bmob3, holdingShares, sharesOutstanding);
  const m1 = fx.periods?.m1?.brl_nok_pct ?? summary?.brl_nok_insights?.month_pct;

  const ma50 = latestAverage(ma50All);
  const ma200 = latestAverage(ma200All);
  const historyEnd = series.at(-1)?.date;
  const selectedSeries = historyEnd ? periodSeries(series, range, historyEnd) : [];
  const yearSeries = historyEnd ? periodSeries(series, "1Y", historyEnd) : [];
  const distribution = fxDistribution(yearSeries.map(point => point.brl_nok), spot);
  const scenario = fxScenario(spot, exposure, scenarioPct);
  const positionInsight = fxHistoricalInsight(distribution, spot, fxRefreshFailed ? null : exposure);
  const fullYear = !!historyEnd && !!yearSeries[0] && Date.parse(historyEnd)-Date.parse(yearSeries[0].date) >= 350*86400000;
  const positionTitle = positionInsight ? ({
    below:"Under historisk bunn", veryLow:"Svært svak BRL mot NOK", low:"Svak BRL mot NOK",
    normal:"BRL innenfor normalområdet", high:"Sterk BRL mot NOK", veryHigh:"Svært sterk BRL mot NOK",
    above:"Over historisk topp", flat:"Uendret historisk kursnivå",
  })[positionInsight.level] : "Historisk posisjon utilgjengelig";
  const positionDescription = positionInsight && distribution ? ({
    below:"Dagens kurs er lavere enn alle observerte dagskurser.",
    above:"Dagens kurs er høyere enn alle observerte dagskurser.",
    veryLow:"Dagens kurs ligger blant de laveste nivåene i perioden.",
    low:"Dagens kurs ligger i nedre kvartil av observerte dagskurser.",
    normal:"Dagens kurs ligger mellom nedre og øvre kvartil, basert på historisk rangering.",
    high:"Dagens kurs ligger i øvre kvartil av observerte dagskurser.",
    veryHigh:"Dagens kurs ligger blant de høyeste nivåene i perioden.",
    flat:"Alle observerte dagskurser er like.",
  })[positionInsight.level] : "Mangler tilstrekkelige kursdata eller dagens kurs.";
  const positionTone = (value:number|null|undefined) => !finite(value)||value===0 ? "neutral" : value>0 ? "positive" : "negative";
  const officialRate = series.at(-1)?.brl_nok;
  const priorOfficial = fx.periods?.d1?.reference_date
    ? series.find(point => point.date === fx.periods?.d1?.reference_date)?.brl_nok
    : series.at(-2)?.brl_nok;
  const dayEffect = !fxRefreshFailed && exposure != null && finite(officialRate) && finite(priorOfficial)
    ? (officialRate - priorOfficial) * exposure : null;
  const selectedStats = rangeStats(selectedSeries);
  const selectedMove = selectedSeries.length >= 2
    ? pctChange(selectedSeries[selectedSeries.length - 1].brl_nok, selectedSeries[0].brl_nok)
    : null;

  const ytdReference = fx.periods?.ytd?.reference_date
    ? series.find((point) => point.date === fx.periods?.ytd?.reference_date)
    : null;
  const isolatedYtdFxM = finite(bmob3) && finite(holdingShares) && finite(spot) && finite(ytdReference?.brl_nok)
    ? bmob3 * holdingShares * (spot - ytdReference.brl_nok) / MILLION
    : null;
  const isolatedYtdFxPerShare = finite(isolatedYtdFxM) && finite(sharesOutstanding) && sharesOutstanding > 0
    ? isolatedYtdFxM * MILLION / sharesOutstanding
    : null;

  const sensitivityMoves = [-10, -5, -1, 0, 1, 5, 10];
  const sensitivity = sensitivityMoves.map((move) => {
    const scenarioFx = finite(spot) ? spot * (1 + move / 100) : null;
    const valueM = finite(scenarioFx) && finite(bmob3) && finite(holdingShares)
      ? scenarioFx * bmob3 * holdingShares / MILLION
      : null;
    const deltaM = finite(scenarioFx) && finite(spot) && finite(bmob3) && finite(holdingShares)
      ? (scenarioFx - spot) * bmob3 * holdingShares / MILLION : null;
    const deltaPerShare = finite(deltaM) && finite(sharesOutstanding) && sharesOutstanding > 0
      ? deltaM * MILLION / sharesOutstanding
      : null;
    return { move, scenarioFx, valueM, deltaM, deltaPerShare };
  });
  const bemobiValueM = sensitivity.find(row => row.move === 0)?.valueM ?? summary?.bemobi_value_mnok;

  const activeDriver = fx.periods?.[driverPeriod];
  const activeDriverLabel = {d1:"siste kursdag", m1:"siste måned", ytd:"hittil i år", y1:"siste år"}[driverPeriod];
  const driverAnalysis = finite(activeDriver?.usd_nok_pct) && finite(activeDriver?.usd_brl_pct)
    ? analyzeFxDrivers(activeDriver.usd_nok_pct, activeDriver.usd_brl_pct)
    : null;
  const displayedDrivers = driverAnalysis ? roundedContributions(driverAnalysis) : null;
  const displayedTotal = displayedDrivers?.total ?? activeDriver?.brl_nok_pct;
  const driverScale = displayedDrivers ? Math.max(0.1, Math.abs(displayedDrivers.nok), Math.abs(displayedDrivers.brl)) : 1;
  const investorTone = finite(displayedTotal) && displayedTotal !== 0
    ? displayedTotal > 0 ? "positive" : "negative"
    : "neutral";
  const investorEffect = finite(displayedTotal) && displayedTotal !== 0
    ? displayedTotal > 0 ? "Positivt" : "Negativt"
    : finite(displayedTotal) ? "Nøytralt" : "Ukjent effekt";
  const refreshWarning = fxRefreshFailed || summaryRefreshFailed;

  return (
    <div className="investorPage fxPage">
      <section className="fxHero">
        <div>
          <span className="eyebrow">VALUTA · OTELLO NAV</span>
          <h2>BRL/NOK som verdidriver</h2>
          <p>Isoler valutaeffekten på Otellos Bemobi-post, se hvor dagens kurs ligger historisk og skill mellom bevegelser i BRL og NOK.</p>
        </div>
        <div className="fxHeroMeta">
          <span>Sist oppdatert</span>
          <strong className="numeric">{fxObservedLabel ?? dateLabel(fx.as_of_date)}</strong>
          {refreshWarning ? <small>Oppfrisking feilet – viser siste lagrede data</small> : null}
        </div>
      </section>

      <section className="fxKpiGrid">
        <article className="card fxKpi primary"><span className="label">BRL/NOK NÅ</span><strong className="numeric">{number(spot, 4)}</strong><small>{isIndicativeSpot ? `Indikativ · Exchangerate.dev${fxObservedLabel ? ` · ${fxObservedLabel}` : ""}${fx.current?.carried_forward ? " · videreført" : ""}` : "Norges Banks referansekurs"} · {signedPct(fx.periods?.d1?.brl_nok_pct)} siste offisielle kursdag</small></article>
        <article className="card fxKpi"><span className="label">SISTE MÅNED</span><strong className={`numeric ${!finite(m1) || m1 === 0 ? "neutral" : m1 > 0 ? "positive" : "negative"}`}>{signedPct(m1)}</strong><small>BRL mot NOK · dagskurser</small></article>
        <article className="card fxKpi accent"><span className="label">VALUTAEFFEKT · SISTE KURSDAG</span><strong className={`numeric ${dayEffect == null || dayEffect === 0 ? "neutral" : dayEffect > 0 ? "positive" : "negative"}`}>{signedNok(dayEffect)}</strong><small>Per OTEC-aksje · isolert Bemobi-effekt, dagskurser</small></article>
        <article className="card fxKpi"><span className="label">SIDEN OSLO-STENGING</span><strong className={`numeric ${!finite(osloFx?.change_pct) || osloFx.change_pct === 0 ? "neutral" : osloFx.change_pct > 0 ? "positive" : "negative"}`}>{signedPct(osloFx?.change_pct, 2)}</strong><small>{waitingOslo ? "Venter på dagens Oslo-stenging" : osloFx ? `Måles til neste Oslo-åpning · ${osloFx.latest_at ? new Date(osloFx.latest_at).toLocaleString("nb-NO", {timeZone:"Europe/Oslo", day:"2-digit", month:"2-digit", hour:"2-digit", minute:"2-digit"}) : ""}` : fxStatusLabel(afterOslo?.fx_movement, afterOsloFailed, afterOslo?.refresh_diagnostics)}</small></article>
      </section>

      <section className="fxTwoColumn fxPrimaryGrid">
      <section className="card fxHistoryCard">
        <div className="fxSectionHead">
          <div><span className="label">HISTORIKK</span><h2>Valutautvikling</h2></div>
          <div className="periodButtons fxRangeButtons" role="group" aria-label="Velg periode">
            {ranges.map((item) => <button className={range === item ? "active" : ""} aria-pressed={range === item} key={item} onClick={() => setRange(item)} type="button">{item === "1W" ? "1U" : item === "1Y" ? "1Å" : item === "3Y" ? "3Å" : item === "5Y" ? "5Å" : item}</button>)}
          </div>
        </div>
        <div className="fxChartControls">
          <div className="periodButtons" role="group" aria-label="Grafvisning">
            <button type="button" className={chartMode === "rate" ? "active" : ""} aria-pressed={chartMode === "rate"} onClick={() => setChartMode("rate")}>BRL/NOK</button>
            <button type="button" className={chartMode === "nav" ? "active" : ""} aria-pressed={chartMode === "nav"} onClick={() => setChartMode("nav")}>Valutaeffekt / NAV</button>
          </div>
          {chartMode === "rate" && <label><input type="checkbox" checked={showReferences} onChange={event => setShowReferences(event.target.checked)} /> Referanselinjer</label>}
        </div>
        <div className="fxHistorySummary">
          <div><span>Endring</span><strong className="numeric">{chartMode === "rate" ? signedPct(selectedMove) : signedNok(exposure != null && selectedSeries.length >= 2 ? (selectedSeries.at(-1)!.brl_nok - selectedSeries[0].brl_nok) * exposure : null)}</strong></div>
          <div><span>Lav</span><strong className="numeric">{number(selectedStats.low, 4)}</strong></div>
          <div><span>Snitt</span><strong className="numeric">{number(selectedStats.average, 4)}</strong></div>
          <div><span>Høy</span><strong className="numeric">{number(selectedStats.high, 4)}</strong></div>
          <div><span>Persentil</span><strong className="numeric">{finite(selectedStats.percentile) ? `${number(selectedStats.percentile, 0)}.` : "–"}</strong></div>
        </div>
        <FxChart ma50All={ma50All} ma200All={ma200All} range={range} series={series} mode={chartMode} exposure={exposure} showReferences={showReferences} median={distribution?.median ?? null} />
        <p className="fxFootnote">Norges Banks dagskurser. {chartMode === "nav" ? "Isolert valutaeffekt fra periodens første observasjon med dagens Bemobi-kurs, beholdning og OTEC-aksjetall; ikke historisk full NAV. Øvrige nøkkeltall viser valutakurs." : "Indikativ intradagkurs er ikke lagt inn i den offisielle historikken."}</p>
      </section>
        <article className="card fxPositionCard fxHistoricalPositionCard">
          <span className="label">DAGENS NIVÅ · HISTORISK POSISJON</span>
          <h2>{positionTitle}</h2>
          <div className="fxPositionHeadline"><strong className="numeric">{number(spot,4)}</strong>{distribution?.percentile != null && <span className={"fxPositionRank "+positionInsight?.tone}>{number(distribution.percentile,1)}. persentil</span>}</div>
          <p className="fxPositionConclusion">{positionDescription}</p>
          {fxRefreshFailed && <p className="fxFootnote">Viser sist tilgjengelige kursdata. NAV-scenario er midlertidig utilgjengelig.</p>}
          {distribution ? <div className="fxPositionGauge">
            <div className="fxPositionTrack fxDistributionTrack" role="img" aria-label={`Kursakse fra ${number(distribution.low,4)} til ${number(distribution.high,4)}. Median ${number(distribution.median,4)}. Dagens kurs ${number(spot,4)}. Fargede yttersoner avgrenset av 10. og 90. persentil.`}>
              <span className="fxDistributionLowZone" style={{left:"0%",width:`${distribution.p10Position}%`}}/>
              <span className="fxDistributionBand" style={{left:`${distribution.p25Position}%`,width:`${distribution.p75Position-distribution.p25Position}%`}}/>
              <span className="fxDistributionHighZone" style={{left:`${distribution.p90Position}%`,width:`${100-distribution.p90Position}%`}}/>
              <i className="fxDistributionMedian" style={{left:`${distribution.medianPosition}%`}}/>
              {distribution.spotPosition != null && <i className="fxDistributionSpot" style={{left:`${distribution.spotPosition}%`}}/>}
            </div>
            <div className="fxPositionEndpoints"><span>Laveste <strong className="numeric">{number(distribution.low,4)}</strong></span><span>Høyeste <strong className="numeric">{number(distribution.high,4)}</strong></span></div>
            <div className="fxPositionLegend"><span><i className="spot"/>Dagens kurs</span><span><i className="median"/>Median {number(distribution.median,4)}</span><span><i className="band"/>Midterste 50 %</span><span><i className="low"/>Under P10</span><span><i className="high"/>Over P90</span></div>
            <p className="fxFootnote">{distribution.count} dagskurser · {dateLabel(yearSeries[0]?.date)}–{dateLabel(historyEnd)}. {fullYear ? "Siste år." : "Tilgjengelig historikk dekker ikke et helt år."} {isIndicativeSpot ? "Dagens kurs er indikativ intradagkurs." : ""}</p>
          </div> : <p className="fxFootnote">For lite kurshistorikk.</p>}
          <div className="fxPositionKpis">
            <div><span>Mot {fullYear ? "1-årsmedian" : "historisk median"}</span><strong className={"numeric "+positionTone(positionInsight?.vsMedian)}>{signedPct(positionInsight?.vsMedian)}</strong></div>
            <div><span>Mot 50-dagers snitt</span><strong className={"numeric "+positionTone(pctChange(spot,ma50))}>{signedPct(pctChange(spot,ma50))}</strong></div>
            <div><span>Mot 200-dagers snitt</span><strong className={"numeric "+positionTone(pctChange(spot,ma200))}>{signedPct(pctChange(spot,ma200))}</strong></div>
            <div><span>Endring til median</span><strong className="numeric">{signedPct(positionInsight?.toMedian)}</strong></div>
          </div>
          <div className="fxPositionNav"><div><span className="label">BETYDNING FOR OTELLO</span><strong className={"numeric "+positionTone(positionInsight?.navDelta)}>{signedNok(positionInsight?.navDelta)}</strong><small>Per OTEC-aksje ved kurs lik historisk median</small></div><p>{positionInsight && positionInsight.navDelta != null ? `Bemobi-postens NOK-verdi endres isolert med ${signedPct(positionInsight.toMedian)}, gitt uendret Bemobi-kurs, beholdning og OTEC-aksjetall.` : "NAV-effekt kan ikke beregnes uten oppdaterte kurs- og beholdningsdata."}</p></div>
          <p className="fxFootnote">Historisk posisjon er ikke et mål på virkelig verdi eller en prognose. Kilde: Norges Banks dagskurser og samme Bemobi-grunnlag som valutakalkulatoren.</p>
          <details className="fxPositionDetails"><summary>Vis detaljert statistikk</summary><div className="fxPositionRows">
            <div><span>Dagens kurs</span><strong className="numeric">{number(spot,4)}</strong></div>
            <div><span>Historisk median</span><strong className="numeric">{number(distribution?.median,4)}</strong></div>
            <div><span>Historisk snitt</span><strong className="numeric">{number(distribution?.average,4)}</strong></div>
            <div><span>10. / 90. persentil</span><strong className="numeric">{number(distribution?.p10,4)} / {number(distribution?.p90,4)}</strong></div>
            <div><span>50 dagers snitt</span><strong className="numeric">{number(ma50,4)}</strong></div>
            <div><span>200 dagers snitt</span><strong className="numeric">{number(ma200,4)}</strong></div>
          </div></details>
        </article>
      </section>

      <section className="fxTwoColumn fxPrimaryGrid">
        <article className="card fxDriverCard">
          <div className="fxSectionHead compact">
            <div><span className="label">VALUTAEFFEKT PÅ BEMOBI</span><h2>Hva driver BRL/NOK?</h2></div>
            <div className="periodButtons fxDriverButtons">
              {(["d1", "m1", "ytd", "y1"] as const).map(key => <button key={key} className={driverPeriod === key ? "active" : ""} aria-pressed={driverPeriod === key} onClick={() => setDriverPeriod(key)} type="button">{{d1:"1D",m1:"1M",ytd:"YTD",y1:"1Å"}[key]}</button>)}
            </div>
          </div>
          <div className={`fxDriverHeadline ${investorTone}`}>
            <strong className="numeric">BRL/NOK {finite(displayedTotal) && displayedTotal < 0 ? "↓" : finite(displayedTotal) && displayedTotal > 0 ? "↑" : "→"} {signedPct(displayedTotal).replace(/[+-]/, "")}</strong>
            <span>{investorEffect} for NOK-verdien av Bemobi</span>
            <small className="numeric">{activeDriverLabel} · {dateLabel(activeDriver?.reference_date)} → {dateLabel(fx.as_of_date)}</small>
          </div>
          {driverAnalysis && displayedDrivers && finite(activeDriver?.usd_nok_pct) && finite(activeDriver?.usd_brl_pct) ? (
            <>
              <div className="fxMainDriver">
                <strong>Hoveddriver: {driverAnalysis.mainDriver ?? "Ingen tydelig"}</strong>
                <p>{driverAnalysis.explanation}</p>
              </div>
              <div className="fxDriverTableHead" aria-hidden="true">
                <span>Driver og bevegelse</span><span>Effekt på BRL/NOK</span>
              </div>
              <DriverRow
                label={driverAnalysis.nokDirection === "sterkere" ? "Sterkere NOK" : driverAnalysis.nokDirection === "svakere" ? "Svakere NOK" : "Uendret NOK"}
                value={displayedDrivers.nok} scale={driverScale}
                explanation={movementText("NOK", driverAnalysis.nokDirection, (1 / (1 + activeDriver.usd_nok_pct / 100) - 1) * 100, (value) => `${number(value, 1)} %`)}
              />
              <DriverRow
                label={driverAnalysis.brlDirection === "sterkere" ? "Sterkere BRL" : driverAnalysis.brlDirection === "svakere" ? "Svakere BRL" : "Uendret BRL"}
                value={displayedDrivers.brl} scale={driverScale}
                explanation={movementText("BRL", driverAnalysis.brlDirection, (1 / (1 + activeDriver.usd_brl_pct / 100) - 1) * 100, (value) => `${number(value, 1)} %`)}
              />
              <div className="fxDriverNet"><strong>Netto</strong><strong className={`numeric ${investorTone}`}>{signedPct(displayedDrivers.total)}</strong></div>
            </>
          ) : <p className="fxDriverUnavailable">Ikke nok data til å forklare driverne i {activeDriverLabel}.</p>}
          <details className="fxDriverDetails">
            <summary>Vis detaljer</summary>
            <p className="fxFormula">BRL/NOK = USD/NOK ÷ USD/BRL</p>
            <dl>
              <div><dt>USD/NOK</dt><dd className="numeric">{signedPct(activeDriver?.usd_nok_pct)}</dd></div>
              <div><dt>USD/BRL</dt><dd className="numeric">{signedPct(activeDriver?.usd_brl_pct)}</dd></div>
              <div><dt>BRL/NOK</dt><dd className="numeric">{signedPct(activeDriver?.brl_nok_pct)}</dd></div>
            </dl>
            <small className="numeric">Periodeendringer fra referansedato {dateLabel(activeDriver?.reference_date)}. Bidragene fordeler samspillet likt. USD/BRL er avledet fra samtidige dagskurser for BRL/NOK og USD/NOK, ikke uavhengig observert. Manglende sammenfallende kursdato gir ingen driverfordeling.</small>
          </details>
        </article>

        <article className="card fxPositionCard fxCalculatorCard">
          <span className="label">VALUTAKALKULATOR</span><h2>Hva betyr en endring i BRL/NOK?</h2>
          <div className="fxCalcHeading"><label htmlFor="fx-scenario">Valutaendring fra dagens kurs</label><strong className="numeric">{signedPct(scenarioPct, 1)}</strong></div>
          <input id="fx-scenario" type="range" min="-30" max="30" step="0.5" value={scenarioPct} onChange={event => setScenarioPct(Number(event.target.value))} disabled={scenario == null || fxRefreshFailed} />
          <div className="fxCalcPresets" role="group" aria-label="Valg av valutaendring">
            {[-10, -5, 0, 5, 10].map(value => <button key={value} type="button" disabled={scenario == null || fxRefreshFailed} className={scenarioPct === value ? "active" : ""} aria-pressed={scenarioPct === value} onClick={() => setScenarioPct(value)}>{value === 0 ? "Nullstill" : signedPct(value, 0)}</button>)}
          </div>
          <div className="fxCalcResults">
            <div><span>BRL/NOK i scenario</span><strong className="numeric">{number(fxRefreshFailed ? null : scenario?.rate, 4)}</strong></div>
            <div><span>Direkte NAV-effekt / OTEC</span><strong className={`numeric ${!scenario || scenario.delta === 0 ? "neutral" : scenario.delta > 0 ? "positive" : "negative"}`}>{signedNok(fxRefreshFailed ? null : scenario?.delta)}</strong></div>
          </div>
          <div className="fxPositionRows">
            <div><span>Bemobi-verdi / OTEC ved dagens kurs</span><strong className="numeric">{signedNok(!fxRefreshFailed && exposure != null && finite(spot) ? exposure * spot : null)}</strong></div>
            <div><span>Effekt av 1 % sterkere BRL</span><strong className="numeric">{signedNok(!fxRefreshFailed && exposure != null && finite(spot) ? exposure * spot * 0.01 : null)}</strong></div>
          </div>
          <p className="fxFootnote">BMOB3-kurs, beholdning og utestående OTEC-aksjer holdes konstant. Kun direkte Bemobi-effekt, ikke full NAV eller kursprognose. {scenario == null || fxRefreshFailed ? "Gyldig oppdatert grunnlag mangler." : ""}</p>
        </article>
      </section>

      <section className="card fxExposureCard">
        <div className="fxSectionHead">
          <div><span className="label">OTELLOS BRL-EKSPONERING</span><h2>Direkte effekt gjennom Bemobi-posten</h2></div>
          <div className="fxExposureHeadline"><span>Bemobi-post</span><strong className="numeric">{finite(bemobiValueM) ? `${number(bemobiValueM, 0)} MNOK` : "–"}</strong></div>
        </div>
        <div className="fxExposureMeta">
          <span className="numeric">{finite(holdingShares) ? `${number(holdingShares / MILLION, 2)}m Bemobi-aksjer` : "Bemobi-beholdning mangler"}</span>
          <span className="numeric">{finite(ownershipPct) ? `${number(ownershipPct, 2)} % eierskap` : ""}</span>
          <span className="numeric">{finite(bmob3) ? `BMOB3 ${number(bmob3, 2)} BRL` : ""}</span>
        </div>
        <div className="fxTableWrap">
          <table className="fxTable">
            <thead><tr><th>BRL-bevegelse</th><th>BRL/NOK</th><th>Bemobi-post</th><th>Endring</th><th>Direkte / OTEC</th></tr></thead>
            <tbody>
              {sensitivity.map((row) => (
                <tr className={row.move === 0 ? "current" : ""} key={row.move}>
                  <td className="numeric" data-label="BRL-bevegelse">{row.move === 0 ? "Dagens kurs" : signedPct(row.move, 0)}</td>
                  <td className="numeric" data-label="BRL/NOK">{number(row.scenarioFx, 4)}</td>
                  <td className="numeric" data-label="Bemobi-post">{finite(row.valueM) ? `${number(row.valueM, 0)} MNOK` : "–"}</td>
                  <td className={`numeric ${finite(row.deltaM) && row.deltaM > 0 ? "positive" : finite(row.deltaM) && row.deltaM < 0 ? "negative" : ""}`} data-label="Endring">{finite(row.deltaM) ? `${row.deltaM > 0 ? "+" : ""}${number(row.deltaM, 1)} MNOK` : "–"}</td>
                  <td className={`numeric ${finite(row.deltaPerShare) && row.deltaPerShare > 0 ? "positive" : finite(row.deltaPerShare) && row.deltaPerShare < 0 ? "negative" : ""}`} data-label="Direkte / OTEC">{signedNok(row.deltaPerShare)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="fxFootnote">BMOB3-kurs og Bemobi-beholdning holdes konstant. Tabellen viser den direkte verdien av Bemobi-posten, ikke full NAV etter opsjonseffekt og øvrige eiendeler. Bruk <a href="#nav-sensitivitet">NAV-sensitivitet</a> for komplett BMOB3 × BRL/NOK-scenario.</p>
      </section>

      <section className="fxTwoColumn fxContextGrid">
        <article className="card fxContextCard">
          <span className="label">VALUTABIDRAG YTD</span>
          <h2 className="numeric">{signedNok(isolatedYtdFxPerShare)}</h2>
          <p>{finite(isolatedYtdFxM) ? `${isolatedYtdFxM > 0 ? "+" : ""}${number(isolatedYtdFxM, 1)} MNOK på Bemobi-posten` : "Ikke nok historikk til å beregne YTD-effekten."}</p>
          <small>Isolert beregning med dagens BMOB3-kurs og beholdning. Dette er ikke symmetrisk NAV-attribusjon.</small>
        </article>
        <BemobiOperationalFxCard />
      </section>

      <FxMacroCard />

      <section className="card fxMethodCard">
        <div><span className="label">METODE OG KILDER</span><p>{fx.method_note}</p></div>
        <div className="fxSources">
          {(fx.sources ?? []).map((source) => source.url ? <a href={source.url} key={source.code} rel="noreferrer" target="_blank">{source.name}</a> : <span key={source.code}>{source.name}</span>)}
          <a href="#brasil">Brasil-makro →</a>
        </div>
      </section>
    </div>
  );
}
