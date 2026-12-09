import { useEffect, useId, useMemo, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react";
import { discountHistoryUrl, investorPeriods, type InvestorPeriod } from "./investorPeriods";
import { fetchPreloadedJson } from "./navigationDataPreload";
import { percentileAssessment } from "./percentileAssessment";
import ResourceNotice from "./ResourceNotice";
import { formatDate, formatNumber } from "./uiFormat";
import { usePollingResource } from "./usePollingResource";
import { usePageUpdate } from "./pageUpdateStatus";
import { closestHistoryIndex, historyPerformance, historicalScenario, historySegments, historyTime, orderedHistory, type HistoryPoint as Point, type HistoryMetric, type HistoryEvent, type HistoryEventGroup, type RollingPoint, rollingHistoryBasis, rollingDiscountMedian, keyHistoryEvents, groupHistoryEvents } from "./historyAnalysisModel";

type Statistics = {
  count: number;
  current_discount_pct?: number | null;
  average_discount_pct?: number | null;
  median_discount_pct?: number | null;
  p10_discount_pct?: number | null;
  p90_discount_pct?: number | null;
  minimum_discount_pct?: number | null;
  minimum_discount_date?: string | null;
  maximum_discount_pct?: number | null;
  maximum_discount_date?: string | null;
  current_percentile?: number | null;
};
type EstimatedHistory = { ready: boolean; from?: string; to?: string; observation_count?: number; chart_point_count?: number; points?: Point[]; statistics?: Statistics; note?: string };
type Payload = { estimated?: EstimatedHistory };
type EconomicNav = { ready: boolean; nav_per_share?: number | null; discount_pct?: number | null; calculated_at?: string | null; as_of_date?: string | null };
type PeriodBundle = { periods?: Record<string, EstimatedHistory>; source_date?: string; missing_periods?: string[] };
type HistoryEventPayload = { ready?: boolean; events?: HistoryEvent[]; missing_program_ends?: number };
const AUTO_REFRESH_MS = 2 * 60 * 1000;

function finiteNumber(value?: number | null): value is number {
  return value != null && Number.isFinite(value);
}

function chartDate(input?: string | null) {
  if (!input) return "–";
  const [year, month, day] = input.slice(0, 10).split("-");
  if (!year || !month || !day) return input;
  return `${day}.${month}.${year}`;
}

function signedPp(value?: number | null) {
  if (!finiteNumber(value)) return "–";
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  return `${sign}${formatNumber(Math.abs(value), 1)} pp`;
}

function PeriodButtons({ selected, onChange }: { selected: InvestorPeriod; onChange: (period: InvestorPeriod) => void }) {
  return (
    <div className="periodButtons" aria-label="Velg historikkperiode">
      {investorPeriods().map((period) => (
        <button type="button" key={period.key} className={period.key === selected.key ? "active" : ""} onClick={() => onChange(period)}>{period.label}</button>
      ))}
    </div>
  );
}

function HistoryChart({ points, stats, mode, fullDaily, median90 = [], median365 = [], eventGroups = [], onEventSelect }: {
  points: Point[]; stats: Statistics; mode: "value" | "discount"; fullDaily: boolean;
  median90?: RollingPoint[]; median365?: RollingPoint[]; eventGroups?: HistoryEventGroup[]; onEventSelect?: (group: HistoryEventGroup) => void;
}) {
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);
  const [selectedIndex, setSelectedIndex] = useState<number | null>(null);
  const [hasKeyboardFocus, setHasKeyboardFocus] = useState(false);
  const instructionsId = useId(), selectionId = useId();
  const usable = useMemo(() => orderedHistory(points), [points]);
  const isValue = mode === "value";
  const metrics: { key: HistoryMetric; className: string }[] = isValue
    ? [{ key: "nav_per_share", className: "estimatedNavLine" }, { key: "otec_price", className: "estimatedPriceLine" }]
    : [{ key: "discount_pct", className: "estimatedDiscountLine" }];
  const rollingSeries = isValue ? [] : [
    {points:median90,className:"historyRolling90",label:"90 dagers median"},
    {points:median365,className:"historyRolling365",label:"365 dagers median"},
  ].filter(series=>series.points.some(p=>finiteNumber(p.median)));
  const referenceValues = isValue ? [] : [stats.p10_discount_pct, stats.median_discount_pct, stats.p90_discount_pct,...rollingSeries.flatMap(s=>s.points.map(p=>p.median))].filter(finiteNumber);
  const values = [...usable.flatMap(p => metrics.map(m => p[m.key]).filter(finiteNumber)), ...referenceValues];
  if (usable.length < 2 || !values.length) return <div className="dataNotice">Venter på nok NAV-observasjoner til grafen.</div>;

  const firstTime = historyTime(usable[0].date), lastTime = historyTime(usable.at(-1)!.date);
  const rawMin = Math.min(...values), rawMax = Math.max(...values);
  const padding = Math.max(isValue ? 0.5 : 1, (rawMax - rawMin) * 0.12);
  const rough = (rawMax - rawMin + 2 * padding) / 5;
  const mag = 10 ** Math.floor(Math.log10(rough));
  const step = ([1, 2, 2.5, 5, 10].find(n => n * mag >= rough) ?? 10) * mag;
  const min = Math.floor((rawMin - padding) / step) * step, max = Math.ceil((rawMax + padding) / step) * step;
  const width = 800, left = 58, right = 756, top = eventGroups.length ? 35 : 19, bottom = 238;
  const x = (date: string) => left + (historyTime(date) - firstTime) / (lastTime - firstTime) * (right - left);
  const y = (n: number) => bottom - (n - min) / (max - min) * (bottom - top);
  const ticks = Array.from({length: Math.round((max-min)/step)+1}, (_,i) => min+i*step);
  const xTickIndexes = Array.from(new Set([0,0.25,0.5,0.75,1].map(r => closestHistoryIndex(usable,firstTime+(lastTime-firstTime)*r))));
  const hasPercentileBand = !isValue && finiteNumber(stats.p10_discount_pct) && finiteNumber(stats.p90_discount_pct);
  const keyboardIndex = selectedIndex == null ? null : Math.min(selectedIndex, usable.length - 1);
  const index = hoverIndex == null ? (hasKeyboardFocus ? keyboardIndex : null) : Math.min(hoverIndex,usable.length-1);
  const hovered = index == null ? null : usable[index];
  const activeX = hovered == null ? null : x(hovered.date);
  const label = isValue ? "Historisk NAV og aksjekurs" : "Historisk rabatt til NAV";
  const gapCount = fullDaily ? usable.filter((p,i) => i > 0 && historyTime(p.date)-historyTime(usable[i-1].date)>7*86_400_000).length : 0;

  const handlePointerMove = (event: PointerEvent<SVGSVGElement>) => {
    const bounds = event.currentTarget.getBoundingClientRect();
    if (bounds.width <= 0) return;
    const ratio = Math.max(0, Math.min(1, ((event.clientX - bounds.left) / bounds.width * width - left) / (right - left)));
    setHoverIndex(closestHistoryIndex(usable, firstTime + ratio * (lastTime-firstTime)));
  };
  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    setSelectedIndex(current => Math.max(0,Math.min(usable.length-1,(current ?? usable.length-1)+(event.key==="ArrowLeft"?-1:1))));
  };
  const keyboardSelection = keyboardIndex == null ? null : usable[keyboardIndex];
  return <div className="axisChart historyChartInteraction historyAnalysisChart" tabIndex={0} role="group" aria-label={label}
    aria-describedby={`${instructionsId} ${selectionId}`}
    onFocus={() => {setHasKeyboardFocus(true);setSelectedIndex(current=>current??usable.length-1);}}
    onBlur={()=>setHasKeyboardFocus(false)} onKeyDown={handleKeyDown}>
    <span id={instructionsId} className="visuallyHidden">Bruk venstre og høyre piltast for å velge et punkt i tidsserien.</span>
    <span id={selectionId} className="visuallyHidden" aria-live="polite">{keyboardSelection && hasKeyboardFocus
      ? `${formatDate(keyboardSelection.date)}. NAV ${formatNumber(keyboardSelection.nav_per_share,2)} kroner. Aksjekurs ${formatNumber(keyboardSelection.otec_price,2)} kroner. Rabatt ${formatNumber(keyboardSelection.discount_pct,1)} prosent.` : ""}</span>
    <svg viewBox="0 0 800 280" role={eventGroups.length ? "group" : "img"} aria-label={label} onPointerMove={handlePointerMove} onPointerLeave={()=>setHoverIndex(null)}>
      {hasPercentileBand && <rect className="historyPercentileBand" x={left} y={Math.min(y(stats.p10_discount_pct!),y(stats.p90_discount_pct!))}
        width={right-left} height={Math.abs(y(stats.p10_discount_pct!)-y(stats.p90_discount_pct!))}/>}
      {ticks.map(tick=><g key={tick}><line className="axisGrid" x1={left} x2={right} y1={y(tick)} y2={y(tick)}/><text className="axisLabel" x={left-8} y={y(tick)+4} textAnchor="end">{formatNumber(tick,step<1?2:step%1?1:0)} {isValue?"kr":"%"}</text></g>)}
      {!isValue && min<=0 && max>=0 && <line className="axisZero" x1={left} x2={right} y1={y(0)} y2={y(0)}/>}
      {!isValue && finiteNumber(stats.median_discount_pct) && <line className="historyMedianLine" x1={left} x2={right} y1={y(stats.median_discount_pct)} y2={y(stats.median_discount_pct)}/>}
      {metrics.flatMap(metric=>historySegments(usable,metric.key,fullDaily).map(segment=>segment.length===1
        ? <circle key={metric.key+segment[0].date} className={metric.className+" historySinglePoint"} cx={x(segment[0].date)} cy={y(segment[0][metric.key]!)} r="2.5"/>
        : <polyline key={metric.key+segment[0].date} className={metric.className} points={segment.map(p=>`${x(p.date).toFixed(1)},${y(p[metric.key]!).toFixed(1)}`).join(" ")}/>))}
      {rollingSeries.flatMap(series=>historySegments(series.points.map(p=>({date:p.date,discount_pct:p.median})),"discount_pct",true).map(segment=>segment.length===1
        ? <circle key={series.className+segment[0].date} className={series.className+" historyRollingPoint"} cx={x(segment[0].date)} cy={y(segment[0].discount_pct!)} r="2.5"/>
        : <polyline key={series.className+segment[0].date} className={series.className} points={segment.map(p=>`${x(p.date).toFixed(1)},${y(p.discount_pct!).toFixed(1)}`).join(" ")}/>))}
      {eventGroups.map(group=><g key={group.date} className="historyEventMarker" role="button" tabIndex={0}
        aria-label={`${group.items.length} hendelser fra ${formatDate(group.date)}. Vis hendelser.`}
        onClick={()=>onEventSelect?.(group)} onKeyDown={event=>{if(event.key==="Enter"||event.key===" "){event.preventDefault();event.stopPropagation();onEventSelect?.(group);}}}>
        <title>{group.items.map(item=>`${formatDate(item.date)}: ${item.company} – ${item.title}`).join("\n")}</title>
        <line x1={x(group.date)} x2={x(group.date)} y1={top} y2={bottom} className="historyEventGuide"/>
        <rect className="historyEventHit" x={x(group.date)-10} y="1" width="20" height="32" rx="3"/>
        <circle className="historyEventDot" cx={x(group.date)} cy="16" r="8"/>
        <text x={x(group.date)} y="19.5" textAnchor="middle" className="historyEventCount">{group.items.length}</text>
      </g>)}
      {xTickIndexes.map((i,j)=><g key={i} className={j>0&&j<xTickIndexes.length-1&&j%2===1?"historyExtraTick":undefined}><line className="axisTick" x1={x(usable[i].date)} x2={x(usable[i].date)} y1={bottom} y2={bottom+6}/><text className="axisLabel" x={x(usable[i].date)} y={bottom+24} textAnchor="middle">{chartDate(usable[i].date)}</text></g>)}
      {hovered && activeX != null && <g aria-hidden="true"><line className="historyHoverGuide" x1={activeX} x2={activeX} y1={top} y2={bottom}/>{metrics.map(metric=>finiteNumber(hovered[metric.key])?<circle key={metric.key} className={metric.key==="otec_price"?"historyHoverPricePoint":"historyHoverPoint"} cx={activeX} cy={y(hovered[metric.key]!)} r="4"/>:null)}</g>}
    </svg>
    {hovered && activeX != null && <div className="historyChartTooltip" data-tooltip-side={activeX >= width / 2 ? "left" : "right"} style={{"--history-tooltip-left":`${activeX / width * 100}%`} as CSSProperties} aria-hidden="true">
      <strong>{formatDate(hovered.date)}</strong><span><em>NAV</em><b>{formatNumber(hovered.nav_per_share,2)} kr</b></span>
      <span><em>OTEC</em><b>{formatNumber(hovered.otec_price,2)} kr</b></span><span><em>Rabatt</em><b>{formatNumber(hovered.discount_pct,1)} %</b></span>
      {rollingSeries.map(series=>{const value=series.points.find(p=>p.date===hovered.date)?.median;return finiteNumber(value)?<span key={series.className}><em>{series.label}</em><b>{formatNumber(value,1)} %</b></span>:null;})}
    </div>}
    <div className="axisChartLegend" aria-hidden="true">{isValue?<><span className="navLegendItem">NAV per aksje</span><span className="priceLegendItem">OTEC-kurs</span></>:<><span className="discountLegendItem">Rabatt / premie</span>{hasPercentileBand&&<span className="percentileBandLegendItem">10.–90. persentil</span>}{finiteNumber(stats.median_discount_pct)&&<span className="medianLegendItem">Periodens median</span>}{rollingSeries.map(series=><span key={series.className} className={series.className+"Legend"}>{series.label}</span>)}</>}</div>
    <p className="chartSummary">Siste historiske observasjon {formatDate(usable.at(-1)?.date)} · NAV {formatNumber(usable.at(-1)?.nav_per_share,2)} kr · OTEC {formatNumber(usable.at(-1)?.otec_price,2)} kr · rabatt {formatNumber(usable.at(-1)?.discount_pct,1)} %.</p>
    {gapCount>0&&<p className="methodNote">{gapCount} opphold på mer enn 7 kalenderdager vises som brudd i linjene; ikke interpolert.</p>}
  </div>;
}

function signedPercent(n?: number | null) {
  if (!finiteNumber(n)) return "–";
  return `${n>=0.05?"+":n<=-0.05?"−":""}${formatNumber(Math.abs(n),1)} %`;
}

function PeriodComparison({periods, bundle, cache, failed}: {periods: InvestorPeriod[]; bundle: PeriodBundle | null; cache: Record<string, EstimatedHistory>; failed: boolean}) {
  return <section className="card historyAxisCard historyAnalysisCard">
    <div className="cardHeader"><div><span className="label">AVKASTNING OG VERDSETTELSE</span><h2>Utvikling fordelt på perioder</h2></div></div>
    <div className="historyAnalysisTableWrap" tabIndex={0} role="region" aria-label="Historisk periodeutvikling">
      <table className="historyAnalysisTable"><thead><tr><th scope="col">Periode / faktisk datointervall</th><th scope="col">NAV</th><th scope="col">OTEC</th><th scope="col">Rabatt</th></tr></thead>
      <tbody>{periods.map(period=>{
        const item=cache[period.key]?.ready?cache[period.key]:bundle?.periods?.[period.key];
        const result=item?.ready?historyPerformance(item.points??[]):null;
        return <tr key={period.key}><th scope="row">{period.label}<small>{result?`${formatDate(result.start.date)} – ${formatDate(result.end.date)}`:"Mangler periodegrunnlag"}</small></th>
        <td className={finiteNumber(result?.nav)?result.nav>=0?"positive":"negative":""}>{signedPercent(result?.nav)}</td>
        <td className={finiteNumber(result?.price)?result.price>=0?"positive":"negative":""}>{signedPercent(result?.price)}</td>
        <td>{signedPp(result?.discount)}</td></tr>;
      })}</tbody></table>
    </div>
    <p className="methodNote">Endring mellom første og siste tilgjengelige observasjon per periode. OTEC viser kursendring, ikke totalavkastning med utbytte. Rabattendring i prosentpoeng.</p>
    {!bundle&&<p className="methodNote">{failed?"Periodepakken kunne ikke hentes. Velg periodene enkeltvis for å fylle ut tabellen.":"Henter forhåndsberegnede perioder …"}</p>}
  </section>;
}

function HistoricalScenarios({stats, nav, price, basis}: {stats: Statistics; nav?: number | null; price?: number | null; basis: string}) {
  const levels=[{label:"Full NAV",discount:0},{label:"10. persentil",discount:stats.p10_discount_pct},{label:"Medianrabatt",discount:stats.median_discount_pct},{label:"90. persentil",discount:stats.p90_discount_pct},{label:"Største historiske rabatt",discount:stats.maximum_discount_pct}];
  return <section className="card historyAxisCard historyAnalysisCard">
    <div className="cardHeader"><div><span className="label">SCENARIER</span><h2>Kurs ved historiske rabattnivåer</h2></div></div>
    <p className="methodNote">NAV {formatNumber(nav,2)} kr · OTEC {formatNumber(price,2)} kr · {basis}</p>
    <div className="historyAnalysisTableWrap" role="region" aria-label="Teoretisk kurs ved rabattnivåer" tabIndex={0}>
      <table className="historyAnalysisTable"><thead><tr><th scope="col">Nivå</th><th scope="col">Rabatt</th><th scope="col">Teoretisk kurs</th><th scope="col">Avvik fra kurs</th></tr></thead><tbody>
      {levels.map(level=>{const s=historicalScenario(nav,level.discount,price);return <tr key={level.label}><th scope="row">{level.label}</th><td>{finiteNumber(level.discount)?`${formatNumber(level.discount,1)} %`:"–"}</td><td>{s.theoretical==null?"–":`${formatNumber(s.theoretical,2)} kr`}</td><td className={s.change==null?"":s.change>=0?"positive":"negative"}>{signedPercent(s.change)}</td></tr>;})}
      </tbody></table>
    </div><p className="methodNote">Illustrative, teoretiske verdier med uendret NAV og rabattnivåene i valgt historikkperiode. Ikke kursmål.</p>
  </section>;
}

export default function EstimatedHistoryPage() {
  const periods = useMemo(() => investorPeriods(), []);
  const [period, setPeriod] = useState(periods[4]);
  const [cache, setCache] = useState<Record<string, EstimatedHistory>>({});
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [bundle, setBundle] = useState<PeriodBundle | null>(null);
  const [bundleFailed, setBundleFailed] = useState(false);
  const [show90,setShow90] = useState(true);
  const [show365,setShow365] = useState(true);
  const [showEvents,setShowEvents] = useState(false);
  const [news,setNews] = useState<HistoryEventPayload | null>(null);
  const [newsFailed,setNewsFailed] = useState(false);
  const [selectedGroup,setSelectedGroup] = useState<HistoryEventGroup | null>(null);
  const data = cache[period.key] ?? bundle?.periods?.[period.key];
  const { data: economicNav } = usePollingResource<EconomicNav>(
    "/api/dashboard/economic",
    AUTO_REFRESH_MS,
    true,
  );
  usePageUpdate(economicNav?.calculated_at, "intraday");

  useEffect(() => {
    let active = true;
    const load = async () => {
      setLoading(true);
      try {
        const payload = await fetchPreloadedJson<Payload>(discountHistoryUrl(period));
        if (!active) return;
        if (payload.estimated) setCache((current) => ({ ...current, [period.key]: payload.estimated! }));
        setFailed(false);
      } catch (error) {
        if (!active) return;
        setFailed(true);
      } finally {
        if (active) setLoading(false);
      }
    };
    void load();
    return () => { active = false; };
  }, [period.key, period.days]);

  useEffect(() => {
    let active = true;
    // One bounded cache bundle, never six expensive independent live requests.
    void fetchPreloadedJson<PeriodBundle>("/api/dashboard/nav-periods").then(payload => {
      if (active) { setBundle(payload); setBundleFailed(false); }
    }).catch(() => { if (active) setBundleFailed(true); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!showEvents) return;
    let active = true;
    setNewsFailed(false);
    void fetchPreloadedJson<HistoryEventPayload>("/api/dashboard/history-events").then(payload=>{
      if(active) {setNews(payload);setNewsFailed(!payload.ready);}
    }).catch(()=>{if(active)setNewsFailed(true);});
    return ()=>{active=false;};
  },[showEvents]);

  const stats = data?.statistics;
  const points = data?.points ?? [];
  const currentDiscount = economicNav?.ready && finiteNumber(economicNav.discount_pct) ? economicNav.discount_pct : null;
  const fullDaily = data?.observation_count != null && points.length === data.observation_count;
  const rollingBasis = useMemo(()=>rollingHistoryBasis(data,cache["3y"]?.ready?cache["3y"]:bundle?.periods?.["3y"]),[data,cache,bundle]);
  const rolling = useMemo(()=>{
    const dates = new Set(data?.points?.map(p=>p.date)??[]);
    return {m90:rollingDiscountMedian(rollingBasis,90).filter(p=>dates.has(p.date)),m365:rollingDiscountMedian(rollingBasis,365).filter(p=>dates.has(p.date))};
  },[data,rollingBasis]);
  const eventGroups = useMemo(()=>{
    const sorted = orderedHistory(data?.points??[]);
    return showEvents&&news?.ready&&sorted.length ? groupHistoryEvents(keyHistoryEvents(news.events??[]),sorted[0].date,sorted.at(-1)!.date) : [];
  },[showEvents,news,data]);
  const newsCoverage = useMemo(()=>keyHistoryEvents(news?.events??[]),[news]);
  const activeGroup = selectedGroup && eventGroups.find(group=>group.date===selectedGroup.date);
  const performance = historyPerformance(points);
  const historical = performance?.end ?? orderedHistory(points).at(-1);
  const useLive = economicNav?.ready === true && finiteNumber(economicNav.nav_per_share) && economicNav.nav_per_share > 0;
  const scenarioNav = useLive ? economicNav.nav_per_share : historical?.nav_per_share;
  const scenarioPrice = useLive ? historicalScenario(scenarioNav, currentDiscount).theoretical : historical?.otec_price;
  const scenarioBasis = useLive ? `Løpende NAV per ${formatDate(economicNav.as_of_date ?? economicNav.calculated_at)}` : `Historisk grunnlag per ${formatDate(historical?.date)}`;
  const medianDiscount = finiteNumber(stats?.median_discount_pct) ? stats.median_discount_pct : null;
  const discountSpread = currentDiscount != null && medianDiscount != null
    ? currentDiscount - medianDiscount
    : null;
  const discountSpreadText = discountSpread == null
    ? "Sammenligning mot median mangler"
    : discountSpread > 0.05
      ? "Bredere enn periodens median"
      : discountSpread < -0.05
        ? "Smalere enn periodens median"
        : "På linje med periodens median";
  const percentile = percentileAssessment(stats?.current_percentile, period.label);
  const hasValidPercentile = finiteNumber(stats?.current_percentile)
    && stats.current_percentile >= 0
    && stats.current_percentile <= 100;

  return (
    <div className="investorPage historyV2">
      <section className="card historyV2Header">
        <div>
          <span className="label">HISTORIKK</span>
          <h2>NAV, aksjekurs og historisk verdsettelse</h2>
          <p>Basert på historiske NAV-beregninger, markedsdata og valutakurser. Kun datoer med godt nok datagrunnlag brukes.</p>
        </div>
        <PeriodButtons selected={period} onChange={next=>{setPeriod(next);setSelectedGroup(null);}} />
      </section>

      {failed && !data && <ResourceNotice kind="error">Kunne ikke hente NAV-historikk.</ResourceNotice>}
      {loading && !data && <ResourceNotice>Beregner NAV-historikk …</ResourceNotice>}
      {data && !data.ready && <ResourceNotice kind="empty">Det finnes foreløpig ikke nok kildebelagt historikk til denne perioden.</ResourceNotice>}

      {data?.ready && stats && (
        <>
          <section className="historyKpiGrid">
            <article className="card historyKpi"><span className="label">Dagens rabatt</span><strong>{formatNumber(currentDiscount)} %</strong><small>{currentDiscount == null ? "Løpende rabatt mangler" : `Live · ${formatDate(economicNav?.calculated_at)}`}</small></article>
            <article className="card historyKpi"><span className="label">Median</span><strong>{formatNumber(stats.median_discount_pct)} %</strong><small>{(data.observation_count ?? stats.count).toLocaleString("nb-NO")} dagsobservasjoner</small></article>
            <article className="card historyKpi"><span className="label">Avvik fra median</span><strong>{signedPp(discountSpread)}</strong><small>{discountSpreadText}</small></article>
            <article className="card historyKpi"><span className="label">Siste historiske persentil</span><strong>{hasValidPercentile ? `${formatNumber(stats.current_percentile, 0)}. persentil` : "–"}</strong><small className="historyPercentileAssessment"><b>{percentile.label}</b><span>{percentile.explanation} Per {formatDate(data.to)}, ikke intradag.</span></small></article>
          </section>

          <div className="historyAnalysisGrid historyChartGrid">
            <section className="card historyAxisCard historyAnalysisCard">
              <div className="cardHeader"><div><span className="label">SUBSTANSVERDI OG MARKED</span><h2>NAV og aksjekurs over tid</h2></div><span className="pill">{loading ? "OPPDATERER" : period.label}</span></div>
              <div className="historySelectedKpis">
                <div><span>NAV per aksje</span><strong>{formatNumber(historical?.nav_per_share,2)} kr</strong><small className={finiteNumber(performance?.nav)?performance.nav>=0?"positive":"negative":""}>{signedPercent(performance?.nav)} i perioden</small></div>
                <div><span>OTEC-kurs</span><strong>{formatNumber(historical?.otec_price,2)} kr</strong><small className={finiteNumber(performance?.price)?performance.price>=0?"positive":"negative":""}>{signedPercent(performance?.price)} i perioden</small></div>
              </div>
              <div className="historyChartControls">
                <label><input type="checkbox" checked={showEvents} onChange={e=>{setShowEvents(e.target.checked);setSelectedGroup(null);}}/> Vis programstart/-slutt og Bemobi-rapporter</label>
              </div>
              <HistoryChart key={period.key+"-value"} points={points} stats={stats} mode="value" fullDaily={fullDaily} eventGroups={eventGroups} onEventSelect={setSelectedGroup}/>
              {showEvents && <div className="historyEventDetails">
                <p className="methodNote">{newsFailed?"Kunne ikke hente hendelser. Slå av og på for å prøve igjen.":!news?.ready?"Henter programdatoer og Bemobi-rapporter …":`${eventGroups.reduce((n,g)=>n+g.items.length,0)} hendelser i perioden. Kun dokumentert programstart, fullført program og Bemobi-kvartalsrapporter fra offisielle kilder.`}</p>
                {newsCoverage.length>0&&<p className="methodNote">Tilgjengelig hendelseshistorikk: {formatDate(newsCoverage[0].date)} – {formatDate(newsCoverage.at(-1)?.date)}. Oppstart vises på meldingsdato eller dokumentert programstart. Programslutt vises på publiseringsdatoen for bekreftet fullføring eller meldingen der akkumulert antall når maksimalgrensen. Planlagte sluttdatoer vises ikke. Bemobi-rapporter vises på publiseringsdato.</p>}
                {eventGroups.length>0&&<div className="historyEventButtons" aria-label="Velg meldingsgruppe">{eventGroups.map(group=><button type="button" key={group.date} className={activeGroup?.date===group.date?"active":""} aria-pressed={activeGroup?.date===group.date} onClick={()=>setSelectedGroup(group)}>{formatDate(group.date)} ({group.items.length})</button>)}</div>}
                {activeGroup&&<div className="historyEventSelection" aria-live="polite"><strong>Hendelser i valgt gruppe</strong>{activeGroup.items.map(item=><article key={item.id}><small>{formatDate(item.date)} · {item.company} · {item.category}</small><span>{item.title}</span>{item.url&&<a href={item.url} target="_blank" rel="noopener noreferrer">{item.source} – originalmelding</a>}</article>)}<button type="button" onClick={()=>setSelectedGroup(null)}>Lukk hendelser</button></div>}
              </div>}
            </section>
            <section className="card historyAxisCard historyAnalysisCard">
              <div className="cardHeader"><div><span className="label">NAV</span><h2>Rabatt til NAV / premie over tid</h2></div><span className="pill">{period.label}</span></div>
              <div className="historySelectedKpis">
                <div><span>Siste historiske rabatt</span><strong>{finiteNumber(historical?.discount_pct) ? `${formatNumber(historical.discount_pct,2)} %` : "–"}</strong><small>{formatDate(historical?.date)}</small></div>
                <div><span>Periodens medianrabatt</span><strong>{finiteNumber(stats.median_discount_pct) ? `${formatNumber(stats.median_discount_pct,2)} %` : "–"}</strong><small>{period.label}</small></div>
              </div>
              <div className="historyChartControls">
                <label><input type="checkbox" checked={show90} onChange={e=>setShow90(e.target.checked)}/> 90 dagers median</label>
                <label><input type="checkbox" checked={show365} onChange={e=>setShow365(e.target.checked)}/> 365 dagers median</label>
              </div>
              <HistoryChart key={period.key+"-discount"} points={points} stats={stats} mode="discount" fullDaily={fullDaily} median90={show90?rolling.m90:[]} median365={show365?rolling.m365:[]}/>
              {(show90||show365)&&<p className="methodNote">Rullerende medianer: {show90&&`90 dager: ${finiteNumber(rolling.m90.at(-1)?.median)?formatNumber(rolling.m90.at(-1)?.median,2)+" %":"utilstrekkelig grunnlag"}.`} {show365&&`365 dager: ${finiteNumber(rolling.m365.at(-1)?.median)?formatNumber(rolling.m365.at(-1)?.median,2)+" %":"utilstrekkelig grunnlag"}.`} Beregnet på komplette, validerte dagsserier i historikkgrunnlaget, med minst 40/180 observasjoner og fullt kalenderintervall; ingen fremtidige observasjoner. Kurven starter når tilstrekkelig historikk finnes.</p>}
              <p className="methodNote">{points.length.toLocaleString("nb-NO")} grafpunkter av {(data.observation_count ?? stats.count).toLocaleString("nb-NO")} dagsobservasjoner. Faktisk tidsakse. {!fullDaily?"Grafen bruker et utvalg av tilgjengelige observasjoner.":""}</p>
            </section>
          </div>
        </>
      )}

      <div className="historyAnalysisGrid historyTableGrid">
        <PeriodComparison periods={periods} bundle={bundle} cache={cache} failed={bundleFailed}/>
        {data?.ready && stats && <HistoricalScenarios stats={stats} nav={scenarioNav} price={scenarioPrice} basis={scenarioBasis}/>}
      </div>

      {data?.ready && stats && (
        <>
          <section className="historyDetailGrid">
            <article className="card"><div className="cardHeader"><div><span className="label">Fordeling</span><h2>Historiske nivåer</h2></div></div><div className="placeholderRows"><div><span>10. persentil</span><strong>{formatNumber(stats.p10_discount_pct)} %</strong></div><div><span>Median</span><strong>{formatNumber(stats.median_discount_pct)} %</strong></div><div><span>90. persentil</span><strong>{formatNumber(stats.p90_discount_pct)} %</strong></div></div></article>
            <article className="card"><div className="cardHeader"><div><span className="label">Ytterpunkter</span><h2>Historisk spenn</h2></div></div><div className="placeholderRows historyRangeRows"><div><span>Største rabatt</span><strong>{formatNumber(stats.maximum_discount_pct)} %</strong><small>{formatDate(stats.maximum_discount_date)}</small></div><div><span>Laveste rabatt / høyeste premie</span><strong>{formatNumber(stats.minimum_discount_pct)} %</strong><small>{formatDate(stats.minimum_discount_date)}</small></div></div></article>
          </section>
          {data.note && <p className="methodNote">{data.note}</p>}
        </>
      )}
    </div>
  );
}
