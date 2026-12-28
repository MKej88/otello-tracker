import { useEffect, useMemo, useState } from "react";
import { discountHistoryUrl, investorPeriods, type InvestorPeriod } from "./investorPeriods";
import { fetchPreloadedJson } from "./navigationDataPreload";
import { percentileAssessment } from "./percentileAssessment";
import ResourceNotice from "./ResourceNotice";
import { formatDate, formatNumber } from "./uiFormat";
import { usePollingResource } from "./usePollingResource";
import { usePageUpdate } from "./pageUpdateStatus";
import { historyPerformance, historicalScenario, historySegments, historyTime, orderedHistory, type HistoryPoint as Point, type HistoryMetric, type HistoryEvent, type HistoryEventGroup, type RollingPoint, rollingHistoryBasis, rollingDiscountMedian, keyHistoryEvents, groupHistoryEvents } from "./historyAnalysisModel";

import { DataChart } from "./DataChart";
import { ChartPeriodPicker } from "./ChartPeriodPicker";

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

function signedPp(value?: number | null) {
  if (!finiteNumber(value)) return "–";
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  return `${sign}${formatNumber(Math.abs(value), 1)} pp`;
}

function PeriodButtons({ selected, onChange }: { selected: InvestorPeriod; onChange: (period: InvestorPeriod) => void }) {
  const periods = investorPeriods();
  return <ChartPeriodPicker options={periods} selected={selected.key}
    onChange={key => onChange(periods.find(period => period.key === key)!)} label="Velg historikkperiode" />;
}

function HistoryChart({ points, stats, mode, fullDaily, median90 = [], median365 = [], eventGroups = [], onEventSelect }: {
  points: Point[]; stats: Statistics; mode: "value" | "discount"; fullDaily: boolean;
  median90?: RollingPoint[]; median365?: RollingPoint[]; eventGroups?: HistoryEventGroup[]; onEventSelect?: (group: HistoryEventGroup) => void;
}) {
  const usable = useMemo(() => orderedHistory(points), [points]);
  const isValue = mode === "value";
  const metrics = isValue
    ? [{ key: "nav_per_share", label: "NAV per aksje", tone: "primary" }, { key: "otec_price", label: "OTEC-kurs", tone: "secondary" }] as const
    : [{ key: "discount_pct", label: "Rabatt / premie", tone: "primary" }] as const;
  const seriesFor = (rows: Point[], metric: HistoryMetric, daily: boolean) =>
    historySegments(rows, metric, daily).map(segment => segment.map(p => ({ x: historyTime(p.date), value: p[metric]! })));
  const actual = metrics.map(metric => ({ ...metric, segments: seriesFor(usable, metric.key, fullDaily) }));
  if (usable.length < 2 || !actual.some(item => item.segments.length > 0)) {
    return <div className="dataNotice">Venter på nok NAV-observasjoner til grafen.</div>;
  }

  const rolling = (isValue ? [] : [
    { points: median90, tone: "secondary" as const, label: "90 dagers median", className: "historyRolling90Legend" },
    { points: median365, tone: "warning" as const, label: "365 dagers median", className: "historyRolling365Legend" },
  ]).filter(item => item.points.some(p => finiteNumber(p.median)));
  const rollingSeries = rolling.map(item => ({
    label: item.label, tone: item.tone, markLatest: false, style: "reference" as const,
    segments: seriesFor(item.points.map(p => ({ date: p.date, discount_pct: p.median })), "discount_pct", true),
  }));
  const band = !isValue && finiteNumber(stats.p10_discount_pct) && finiteNumber(stats.p90_discount_pct)
    ? [stats.p10_discount_pct, stats.p90_discount_pct] as const : undefined;
  const median = isValue ? null : stats.median_discount_pct;
  const observations = new Map(usable.map(point => [historyTime(point.date), point]));
  const spansZero = !isValue && (usable.some(p => finiteNumber(p.discount_pct) && p.discount_pct <= 0) || (band?.[0] ?? 1) <= 0)
    && (usable.some(p => finiteNumber(p.discount_pct) && p.discount_pct >= 0) || (band?.[1] ?? -1) >= 0);
  const gapCount = fullDaily ? usable.filter((p, i) => i > 0 && historyTime(p.date) - historyTime(usable[i - 1].date) > 7 * 86_400_000).length : 0;
  const latest = usable.at(-1)!;
  return <div className="historyAnalysisChart">
    <DataChart label={isValue ? "Historisk NAV og aksjekurs" : "Historisk rabatt til NAV"} series={[...actual, ...rollingSeries]}
      unit={isValue ? "kr" : "%"}
      xDomain={[historyTime(usable[0].date), historyTime(latest.date)]} band={band}
      references={[...(spansZero ? [{ value: 0, solid: true }] : []), ...(finiteNumber(median) ? [{ value: median, tone: "light" as const }] : [])]}
      extraValues={x => {
        const p = observations.get(x);
        return isValue ? [{ label: "Rabatt", value: finiteNumber(p?.discount_pct) ? formatNumber(p.discount_pct, 2) + " %" : "–" }]
          : [{ label: "NAV", value: finiteNumber(p?.nav_per_share) ? formatNumber(p.nav_per_share, 2) + " kr" : "–" },
            { label: "OTEC", value: finiteNumber(p?.otec_price) ? formatNumber(p.otec_price, 2) + " kr" : "–" }];
      }}
      extraTop={eventGroups.length > 0} foreground={eventGroups.length ? ({ x, top, bottom }) => eventGroups.map(group => {
        const px = x(historyTime(group.date));
        return <g key={group.date} className="historyEventMarker" role="button" tabIndex={0}
          aria-label={`${group.items.length} hendelser fra ${formatDate(group.date)}. Vis hendelser.`}
          onClick={() => onEventSelect?.(group)} onKeyDown={event => {
            if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onEventSelect?.(group); }
          }}>
          <title>{group.items.map(item => `${formatDate(item.date)}: ${item.company} – ${item.title}`).join("\n")}</title>
          <line x1={px} x2={px} y1={top} y2={bottom} className="historyEventGuide" />
          <rect className="historyEventHit" x={px - 10} y="1" width="20" height="32" rx="3" />
          <circle className="historyEventDot" cx={px} cy="16" r="8" />
          <text x={px} y="19.5" textAnchor="middle" className="historyEventCount">{group.items.length}</text>
        </g>;
      }) : undefined}
      legend={<div className="axisChartLegend">{isValue ? <><span className="navLegendItem">NAV per aksje</span><span className="priceLegendItem">OTEC-kurs</span></>
        : <><span className="discountLegendItem">Rabatt / premie</span>
          {band && <span className="percentileBandLegendItem">10.–90. persentil</span>}
          {finiteNumber(median) && <span className="medianLegendItem">Periodens median</span>}
          {rolling.map(item => <span key={item.label} className={item.className}>{item.label}</span>)}</>}</div>} />
    <p className="chartSummary">Siste historiske observasjon {formatDate(latest.date)} · NAV {formatNumber(latest.nav_per_share,2)} kr · OTEC {formatNumber(latest.otec_price,2)} kr · rabatt {formatNumber(latest.discount_pct,1)} %.</p>
    {gapCount > 0 && <p className="methodNote">{gapCount} opphold på mer enn 7 kalenderdager vises som brudd i linjene; ikke interpolert.</p>}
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
