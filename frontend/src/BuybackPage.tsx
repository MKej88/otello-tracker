import { useEffect, useMemo, useState } from "react";
import { fetchPreloadedJson } from "./navigationDataPreload";
import LoadingPlaceholder from "./LoadingPlaceholder";
import ResourceNotice from "./ResourceNotice";
import { usePageUpdate } from "./pageUpdateStatus";
import { usePollingResource } from "./usePollingResource";
import type { MarketQuotePayload } from "./marketQuoteModel";
import { simulateBuyback, priceGate, verifiedProgress, completionTempos, type BuybackProgressPoint } from "./buybackAnalysisModel";
import { BuybackProgressChart } from "./BuybackProgressChart";
import { BuybackBacktestChart, BuybackProgramHistory, type ProgramHistoryPayload } from "./BuybackHistoryCards";
import { BuybackForecastArchive } from "./BuybackForecastArchive";
import "./buyback-page.css";

type Program = {
  external_id?: string;
  external_program_id?: string | null;
  start_date?: string | null;
  end_date?: string | null;
  max_shares?: number | null;
  cumulative_shares?: number | null;
  remaining_shares?: number | null;
  average_purchase_price_nok?: string | number | null;
  max_price_nok?: number | null;
  progress_pct?: number | null;
  cash_spent_nok?: string | number | null;
  vwap_nok?: string | number | null;
  share_count_nav_effect_per_share_nok?: number | null;
};

type LatestWeek = {
  external_program_id?: string | null;
  period_start?: string | null;
  trade_date?: string | null;
  shares?: number | null;
  avg_price_nok?: string | number | null;
  amount_nok?: string | number | null;
  cumulative_program_shares?: number | null;
  cumulative_program_amount_nok?: string | number | null;
  treasury_shares_after?: number | null;
  market_volume_shares?: number | null;
  volume_share_pct?: number | null;
  safe_harbour_capacity_shares?: number | null;
  safe_harbour_utilization_pct?: number | null;
};

type Shares = {
  total_shares?: number | null;
  treasury_shares?: number | null;
  outstanding_shares?: number | null;
  effective_from?: string | null;
  treasury_source?: string | null;
};

type ForecastWeek = {
  from?: string;
  to?: string;
  expected_trading_days?: number;
};

type Forecast = {
  ready?: boolean;
  status?: string;
  forecast_week?: ForecastWeek;
  forecast_as_of_date?: string;
  expected_volume_through?: string | null;
  volume_through?: string | null;
  volume_model?: {
    adv20_shares?: number | null;
    forecast_adv20_shares?: number | null;
    volume_outlier_days?: number;
    volume_adjustment_pct?: number;
    safe_harbour_share?: number | null;
    week_start_capacity_estimate_shares?: number | null;
    volume_through?: string | null;
  };
  price_model?: {
    latest_close_nok?: number | null;
    program_cap_nok?: number | null;
    headroom_pct?: number | null;
    state?: string | null;
  };
  estimate?: {
    base_case_shares?: number | null;
    low_shares?: number | null;
    high_shares?: number | null;
    utilization_factor?: number | null;
    confidence?: string | null;
    warning?: string | null;
  };
};

type BacktestWeek = {
  period_start: string;
  period_end: string;
  actual_shares: number;
  walk_forward_prediction_shares: number;
  legacy_prediction_shares?: number;
  market_volume_shares?: number | null;
  actual_volume_share_pct?: number | null;
  safe_harbour_utilization_pct?: number | null;
  forecast_error_shares?: number | null;
  forecast_error_pct?: number | null;
};

type Dashboard = {
  ready: boolean;
  status?: string;
  as_of_date?: string;
  program?: Program;
  latest_week?: LatestWeek | null;
  program_progress?: BuybackProgressPoint[];
  shares?: Shares | null;
  forecast?: Forecast;
  backtest?: {
    legacy_metrics?: { wmape_pct?: number | null };
    metrics?: {
      weeks?: number;
      median_ape_pct?: number | null;
      wmape_pct?: number | null;
      within_10_pct?: number | null;
      within_20_pct?: number | null;
    };
    weeks?: BacktestWeek[];
  };
  completion?: {
    pace_shares_per_week?: number | null;
    basis?: string;
    estimated_weeks_remaining?: number | null;
    estimated_completion_date?: string | null;
    program_end_date?: string | null;
    extends_beyond_program_end?: boolean;
    price_cap_blocked?: boolean;
  };
  methodology_note?: string;
  nav_effect?: {
    per_share_nok?: number | null;
    pct?: number | null;
  };
};

type EconomicNav = { ready: boolean; nav_per_share?: number | null; shares_outstanding?: number | null; calculated_at?: string | null; as_of_date?: string | null };
const AUTO_REFRESH_MS = 2 * 60 * 1000;
const integer = new Intl.NumberFormat("nb-NO", { maximumFractionDigits: 0 });

function value(input: number | string | null | undefined, digits = 1) {
  if (input == null || input === "") return "–";
  const numeric = Number(input);
  if (!Number.isFinite(numeric)) return "–";
  return numeric.toLocaleString("nb-NO", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits
  });
}

function finiteNumber(input: number | string | null | undefined) {
  if (input == null || input === "") return null;
  const numeric = Number(input);
  return Number.isFinite(numeric) ? numeric : null;
}

function signedKr(input: number | null | undefined, digits = 2) {
  if (input == null || !Number.isFinite(input)) return "–";
  return `${input > 0 ? "+" : ""}${value(input, digits)} kr`;
}

function signedPercentage(input: number | null | undefined, digits = 2) {
  if (input == null || !Number.isFinite(input)) return "–";
  return `${input > 0 ? "+" : ""}${value(input, digits)} %`;
}

function effectTone(input: number | null | undefined) {
  if (input == null || !Number.isFinite(input) || input === 0) return "neutral";
  return input > 0 ? "positive" : "negative";
}

function count(input: number | null | undefined) {
  return input == null || !Number.isFinite(input) ? "–" : integer.format(input);
}

function dateLabel(input?: string | null) {
  if (!input) return "–";
  const [year, month, day] = input.split("-");
  return year && month && day ? `${day}.${month}.${year}` : input;
}

function statusLabel(input?: string | null) {
  const labels: Record<string, string> = {
    HIGH: "HØY",
    MEDIUM: "MIDDELS",
    LOW: "LAV",
    OK: "AKTIVT",
    PRICE_CAP_BLOCKED: "MAKS KJØPSPRIS",
    AWAITING_WEEKLY_VOLUME: "VENTER PÅ UKESVOLUM",
    OPEN: "ÅPEN",
    TIGHT: "NÆR MAKS KJØPSPRIS",
    ABOVE_CAP: "OVER MAKS KJØPSPRIS",
    UNKNOWN: "UKJENT"
  };
  return input ? labels[input.toUpperCase()] ?? input : "–";
}

function completionText(data?: Dashboard["completion"]) {
  if (!data?.estimated_weeks_remaining) return "Ikke beregnbart";
  const weeks = `${data.estimated_weeks_remaining} ${data.estimated_weeks_remaining === 1 ? "uke" : "uker"}`;
  return data.estimated_completion_date
    ? `ca. ${weeks} · ${dateLabel(data.estimated_completion_date)}`
    : `ca. ${weeks}`;
}

function sourceLabel(input?: string | null) {
  return input === "LATEST_BUYBACK" ? "Siste buyback-melding" : "Rapportert aksjetall";
}

function percentage(input: number | null | undefined, digits = 1) {
  return input == null || !Number.isFinite(input) ? "–" : `${value(input, digits)} %`;
}

function osloDateKey(now = new Date()) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Europe/Oslo",
    year: "numeric",
    month: "2-digit",
    day: "2-digit"
  }).formatToParts(now);
  const year = parts.find((part) => part.type === "year")?.value;
  const month = parts.find((part) => part.type === "month")?.value;
  const day = parts.find((part) => part.type === "day")?.value;
  return year && month && day ? `${year}-${month}-${day}` : null;
}

function weekStartKey(input?: string | null) {
  if (!input || !/^\d{4}-\d{2}-\d{2}$/.test(input)) return null;
  const date = new Date(`${input}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return null;
  const weekday = date.getUTCDay() || 7;
  date.setUTCDate(date.getUTCDate() - weekday + 1);
  return date.toISOString().slice(0, 10);
}

function addDaysKey(input: string, days: number) {
  const date = new Date(`${input}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function forecastPeriodLabel(week?: ForecastWeek) {
  const currentWeek = weekStartKey(osloDateKey());
  const forecastWeek = weekStartKey(week?.from);
  if (!currentWeek || !forecastWeek) return "Kommende uke";
  if (forecastWeek === currentWeek) return "Denne uken";
  if (forecastWeek === addDaysKey(currentWeek, 7)) return "Neste uke";
  return forecastWeek > currentWeek ? "Kommende uke" : "Siste prognose";
}

export default function BuybackPage() {
  const [data, setData] = useState<Dashboard | null>(null);
  const [failed, setFailed] = useState(false);
  const [scenarioInput, setScenarioInput] = useState<string | null>(null);
  const {data: programHistory, refreshFailed: programHistoryFailed} = usePollingResource<ProgramHistoryPayload>("/api/dashboard/history-events", 10 * 60 * 1000, true);
  const {data: economic, refreshFailed: economicFailed} = usePollingResource<EconomicNav>("/api/dashboard/economic",AUTO_REFRESH_MS,true);
  const {data: quotes, refreshFailed: quotesFailed} = usePollingResource<MarketQuotePayload>("/api/market/quotes",AUTO_REFRESH_MS,true);
  usePageUpdate(data?.as_of_date, "daily");

  useEffect(() => {
    let active = true;
    const load = () => {
      fetchPreloadedJson<Dashboard>("/api/buybacks/dashboard")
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
    load();
    const timer = window.setInterval(load, AUTO_REFRESH_MS);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, []);

  const program = data?.program;
  const latest = data?.latest_week;
  const shares = data?.shares;
  const forecast = data?.forecast;
  const estimate = forecast?.estimate;
  const volume = forecast?.volume_model;
  const price = forecast?.price_model;
  const metrics = data?.backtest?.metrics;
  const weeks = useMemo(() => [...(data?.backtest?.weeks ?? [])].reverse(), [data]);
  const progress = finiteNumber(program?.progress_pct);
  const currentCap = finiteNumber(program?.max_price_nok);
  const quote = quotes?.symbols?.OTEC;
  const lastPrice = quote?.ready && quote.currency==="NOK" ? finiteNumber(quote.last) : null;
  const gate = priceGate(lastPrice,currentCap);
  const matchingProgram = !!latest?.external_program_id && latest.external_program_id===(program?.external_id??program?.external_program_id);
  const navBasisMatches = economic?.ready===true && !economicFailed && economic.shares_outstanding!=null && shares?.outstanding_shares!=null && economic.shares_outstanding===shares.outstanding_shares;
  const remaining = finiteNumber(program?.remaining_shares);
  const maximum = finiteNumber(program?.max_shares);
  const currentNav = navBasisMatches ? finiteNumber(economic?.nav_per_share) : null;
  const assumedPrice = currentCap!=null&&currentCap>0&&lastPrice!=null&&lastPrice>0 ? Math.min(currentCap,lastPrice) : currentCap;
  const scenarioPrice = scenarioInput===null?assumedPrice:finiteNumber(scenarioInput);
  const scenario = matchingProgram ? simulateBuyback(currentNav,shares?.outstanding_shares,remaining,scenarioPrice,currentCap) : null;
  const baseScenario = matchingProgram ? simulateBuyback(currentNav,shares?.outstanding_shares,remaining,assumedPrice,currentCap) : null;
  const estimatedCash = matchingProgram&&remaining!=null&&remaining>=0&&assumedPrice!=null&&assumedPrice>0 ? remaining*assumedPrice : null;
  const actualPoints = useMemo(()=>matchingProgram?verifiedProgress(data?.program_progress??[],program?.start_date,latest?.trade_date,program?.cumulative_shares,maximum):[],[data,matchingProgram,program,latest,maximum]);
  const canProject = matchingProgram && !failed && !quotesFailed && (gate.state==="open"||gate.state==="tight"||gate.state==="at") && forecast?.ready===true && forecast.status==="OK" && price?.state!=="ABOVE_CAP" && !!actualPoints.length;
  const tempos = completionTempos({asOf:data?.as_of_date,latest:latest?.trade_date,firstEnd:forecast?.forecast_week?.to,remaining,maximum,deadline:program?.end_date,low:estimate?.low_shares,base:estimate?.base_case_shares,high:estimate?.high_shares,allowed:canProject});
  const baseTempo = tempos.find(t=>t.key==="base");
  const completionWarning = baseTempo?.beyond===true;
  const headroom = price?.headroom_pct ?? (
    price?.program_cap_nok != null && price.latest_close_nok != null && price.latest_close_nok > 0
      ? (price.program_cap_nok / price.latest_close_nok - 1) * 100
      : null
  );
  const rangeSpan = (estimate?.high_shares ?? 0) - (estimate?.low_shares ?? 0);
  const basePosition = rangeSpan > 0
    ? Math.max(0, Math.min(100, ((estimate?.base_case_shares ?? 0) - (estimate?.low_shares ?? 0)) / rangeSpan * 100))
    : 50;
  const programCashSpent = finiteNumber(program?.cash_spent_nok)
    ?? finiteNumber(latest?.cumulative_program_amount_nok);
  const programVwap = finiteNumber(program?.vwap_nok)
    ?? finiteNumber(program?.average_purchase_price_nok);
  const navEffect = data?.nav_effect?.per_share_nok;
  const navEffectPct = data?.nav_effect?.pct;
  const grossShareEffect = program?.share_count_nav_effect_per_share_nok;
  const cashEffectPerShare = navEffect != null && grossShareEffect != null
    ? navEffect - grossShareEffect
    : null;

  if (data == null && !failed) {
    return <LoadingPlaceholder className="loadingPlaceholderPage" label="Laster tilbakekjøpsdata" />;
  }

  if (failed && data == null) {
    return (
      <ResourceNotice kind="error">
        <strong>Kunne ikke hente tilbakekjøpsdata.</strong>
        <span>Investoroversikten er midlertidig utilgjengelig.</span>
      </ResourceNotice>
    );
  }

  if (!data?.ready) {
    return (
      <div className="buybackPage">
        <div className="buybackNotice">
          <strong>Tilbakekjøpssiden mangler et aktivt datagrunnlag.</strong>
          <span>Status: {statusLabel(data?.status)}</span>
        </div>
        <BuybackForecastArchive/>
        <BuybackProgramHistory data={programHistory} failed={programHistoryFailed}/>
      </div>
    );
  }

  return (
    <div className="buybackPage">
      <section className="buybackHero card cardPrimary investorBuybackHero simplifiedBuybackHero">
        <div className="buybackHeroCopy">
          <div className="cardHeader"><span className="label">Verdiskaping fra tilbakekjøp</span><span className="pill">Programstatus · {dateLabel(latest?.trade_date)}</span></div>
          <div className="buybackHeroValues">
            <div><span className="label">Netto NAV-effekt hittil</span><h2 className={`numeric ${effectTone(navEffect)}`}>{navEffect == null ? "–" : `${signedKr(navEffect, 2)} NAV per aksje`}</h2><strong className={`buybackHeroSubEffect ${effectTone(navEffectPct)} numeric`}>{signedPercentage(navEffectPct, 2)} siden programstart</strong></div>
            <div><span className="label">Potensiell ytterligere NAV-effekt</span><h2 className={`numeric ${effectTone(baseScenario?.effect)}`}>{signedKr(baseScenario?.effect,3)} per aksje</h2><small className="buybackMuted">Forutsatt fullføring til {value(assumedPrice,2)} kr per aksje; ikke realisert.</small></div>
          </div>
          <p>Nettoeffekten viser beregnet endring i NAV per gjenværende aksje etter fradrag for brukt kapital. Potensialet bygger på løpende NAV og dokumentert gjenværende mandat.</p>
          {progress!=null&&<div className="buybackProgressTrack" role="progressbar" aria-label="Programfremdrift" aria-valuenow={Math.max(0,Math.min(100,progress))} aria-valuemin={0} aria-valuemax={100}><span style={{width:`${Math.max(0,Math.min(100,progress))}%`}}/></div>}
          <div className="buybackProgressLabels"><strong className="numeric">{progress==null?"Fremdrift ukjent":`${value(progress,1)} % gjennomført`}</strong><span className="numeric">{count(program?.cumulative_shares)} kjøpt · {count(program?.remaining_shares)} gjenstår</span></div>
          <div className="buybackHeroFacts">
            <div><span>Aksjer kjøpt tilbake</span><strong>{count(program?.cumulative_shares)} / {count(maximum)}</strong></div>
            <div><span>Kapital brukt</span><strong>{programCashSpent==null?"–":`${value(Math.abs(programCashSpent)/1e6,1)} mill. kr`}</strong></div>
            <div><span>Estimert kapitalbehov</span><strong>{estimatedCash==null?"–":`${value(estimatedCash/1e6,1)} mill. kr`}</strong></div>
            <div><span>Gjennomsnittlig kjøpskurs</span><strong>{programVwap==null?"–":`${value(programVwap,2)} kr`}</strong></div>
            <div><span>Estimert programslutt</span><strong>{remaining===0?"Kjøpsgrense nådd":baseTempo?.date?dateLabel(baseTempo.date):"Ikke beregnbart"}</strong><small>{baseTempo?.beyond?"Utover mandatperioden":gate.state==="blocked"?"Kurs over pristak":"Betinget av normaltempo"}</small></div>
            <div><span>Mandatperiode</span><strong>{dateLabel(program?.start_date)} – {dateLabel(program?.end_date)}</strong><small>Planlagt sluttdato, ikke fullføringsdato</small></div>
          </div>
        </div>
      </section>

      {(completionWarning || failed) && (
        <div className="buybackAlerts">
          {completionWarning && (
            <div className="buybackAlert">
              <strong>Estimert tempo rekker utover dagens programperiode.</strong>
              <span>Dette betyr ikke at programmet automatisk forlenges; mandatet må vurderes mot kommende børsmeldinger.</span>
            </div>
          )}
          {failed && (
            <div className="buybackAlert neutralAlert">
              <strong>Ny oppdatering feilet.</strong><span>Viser sist vellykket hentede data.</span>
            </div>
          )}
        </div>
      )}

      <section className="buybackAnalysisGrid">
        <article className="card cardStandard buybackDetail">
          <div className="cardHeader"><div><span className="label">Fremdrift</span><h2>Akkumulerte tilbakekjøp</h2></div></div>
          <BuybackProgressChart points={actualPoints} maximum={maximum} tempos={tempos} deadline={program?.end_date}/>
          <div className="buybackTempoGrid">{tempos.map(t=><div key={t.key}><span>{t.label}</span><strong>{t.date?dateLabel(t.date):"–"}</strong><small>{t.date&&t.pace!=null?`${count(Math.round(t.pace))} aksjer/uke`:"Ikke beregnbart"}{t.beyond?" · utover mandat":""}</small></div>)}</div>
          <p className="accuracyNote">Faktisk serie bruker rapporterte akkumulerte aksjer fra samme program, ikke backtest. Tempoeksemplene viderefører siste tilgjengelige ukeprognoses lav/base/høy, med konstant uketempo, maksgrense og uendret kjøpsadgang. Ikke sannsynlighetsintervall eller prognose for en eventuell mandatforlengelse. Datoer utover 104 uker vises ikke. Ikke-rapporterte kjøp er ukjente.</p>
          {!canProject&&<p className="accuracyNote">Ingen fremskrivning: krever tilgjengelig kurs under/ved gjeldende pristak, fersk prognose og avstemt kjøpshistorikk.</p>}
        </article>
        <article className="card cardStandard buybackDetail">
          <div className="cardHeader"><div><span className="label">Makspris</span><h2>Kurs mot maksimal kjøpspris</h2></div><span className={`buybackConfidence ${gate.state==="open"?"":"warn"}`}>{({open:"UNDER PRISTAK",tight:"NÆR PRISTAK",at:"VED PRISTAK",blocked:"OVER PRISTAK",unknown:"UKJENT"})[gate.state]}</span></div>
          <div className="buybackHeroFacts buybackPriceFacts"><div><span>Siste OTEC-kurs</span><strong>{lastPrice==null?"–":`${value(lastPrice,2)} kr`}</strong><small>{dateLabel(quote?.trading_date)} · {quote?.source??"Kurskilde"}</small></div><div><span>Gjeldende maksimal kjøpspris</span><strong>{currentCap==null?"–":`${value(currentCap,2)} kr`}</strong></div></div>
          {lastPrice!=null&&currentCap!=null&&lastPrice>0&&currentCap>0&&<div className="buybackPriceTrack" role="img" aria-label={`Kurs ${value(lastPrice,2)} kr, pristak ${value(currentCap,2)} kr`}><span className={`buybackPriceFill ${gate.state}`} style={{width:`${lastPrice/Math.max(lastPrice,currentCap)/1.12*100}%`}}/><i style={{left:`${currentCap/Math.max(lastPrice,currentCap)/1.12*100}%`}}/></div>}
          <div className="buybackRows"><div><span>Avstand til pristak (mulig kursendring)</span><strong className={`numeric ${gate.state==="blocked"?"negative":gate.state==="open"?"positive":""}`}>{signedPercentage(gate.headroom,1)}</strong></div><div><span>Kurs ved ukeprognose</span><strong>{value(price?.latest_close_nok,2)} kr</strong></div><div><span>Makspris ved prognosetidspunkt</span><strong>{value(price?.program_cap_nok,2)} kr</strong></div></div>
          <p className="accuracyNote">Siste tilgjengelige markedskurs kan være sluttkurs eller forsinket. Pristaket alene avgjør ikke om kjøp kan gjennomføres. {quotesFailed?"Kursoppdatering feilet; estimert programslutt er skjult.":gate.state==="blocked"?"Kursen er over pristaket; fullføringsdato vises ikke under denne forutsetningen.":""}</p>
        </article>
      </section>

      <section className="buybackAnalysisGrid">
        <article className="card cardStandard buybackDetail">
          <div className="cardHeader"><div><span className="label">Betinget scenario</span><h2>Simuler resterende tilbakekjøp</h2></div></div>
          <div className="buybackHeroFacts buybackScenarioInputs"><div><span>NAV per aksje</span><strong>{currentNav==null?"–":`${value(currentNav,2)} kr`}</strong><small>{dateLabel(economic?.as_of_date)}</small></div><div><span>Utestående aksjer</span><strong>{count(shares?.outstanding_shares)}</strong></div><div><span>Gjenstående aksjer</span><strong>{count(remaining)}</strong></div></div>
          <label className="buybackScenarioLabel">Gjennomsnittlig fremtidig kjøpskurs (kr)
            <input type="number" min="0.01" max={currentCap??undefined} step="0.01" value={scenarioInput??(assumedPrice?.toFixed(2)??"")} onChange={e=>setScenarioInput(e.target.value)}/>
          </label>
          {currentCap!=null&&currentCap>=.01&&<input className="buybackScenarioRange" aria-label="Gjennomsnittlig fremtidig kjøpskurs" type="range" min=".01" max={currentCap} step=".01" value={Math.max(.01,Math.min(currentCap,scenarioPrice??currentCap))} onChange={e=>setScenarioInput(e.target.value)}/>}
          <button type="button" className="buybackReset" onClick={()=>setScenarioInput(null)}>Bruk siste kurs, begrenset til pristak</button>
          {!scenario&&<p className="accuracyNote">Scenario kan ikke beregnes: krever samsvarende NAV- og aksjegrunnlag, gyldig mandat og positiv kjøpskurs innen pristaket.</p>}
          <div className="buybackHeroFacts buybackScenarioResults"><div><span>NAV etter fullføring</span><strong>{scenario?`${value(scenario.after,3)} kr`:"–"}</strong></div><div><span>Ytterligere NAV-effekt</span><strong className={effectTone(scenario?.effect)}>{signedKr(scenario?.effect,3)}</strong></div><div><span>Kapitalbehov</span><strong>{scenario?`${value(scenario.cash/1e6,2)} mill. kr`:"–"}</strong></div><div><span>Endring i NAV</span><strong className={effectTone(scenario?.pct)}>{signedPercentage(scenario?.pct,3)}</strong></div></div>
          <p className="accuracyNote">Forutsetter fullføring, uendret verdi av øvrige eiendeler og gjeld, ingen transaksjonskostnader og reduksjon av utestående aksjer. Vurderer ikke tilgjengelig likviditet, kjøpsadgang eller faktisk gjennomførbarhet.</p>
        </article>
        <article className="card cardStandard buybackDetail buybackEffectBridgeCard">
          <div className="cardHeader"><div><span className="label">Slik oppstår effekten</span><h2>Fra tilbakekjøp til NAV-effekt</h2></div></div>
          <div className="buybackRows buybackEffectRows">
            <div><span>Effekt av færre aksjer</span><strong className="numeric">{signedKr(grossShareEffect, 2)}</strong></div>
            <div><span>Kapital brukt i programmet, effekt per aksje</span><strong className="numeric">{signedKr(cashEffectPerShare, 2)}</strong></div>
            <div className="buybackEffectTotal"><span>Netto verdi skapt</span><strong className={`numeric ${effectTone(navEffect)}`}>{signedKr(navEffect, 2)} per aksje</strong></div>
            <div><span>Netto NAV-effekt</span><strong className={`numeric ${effectTone(navEffectPct)}`}>{signedPercentage(navEffectPct, 2)}</strong></div>
            <div><span>Utestående aksjer</span><strong>{count(shares?.outstanding_shares)}</strong></div>
          </div>
          <p className="accuracyNote">Historisk beregnet nettoeffekt fra eksisterende NAV-modell; ikke det samme som realisert kontantgevinst eller fremtidig kursavkastning.</p>
        </article>
      </section>

      <div className="buybackSectionIntro">
        <span className="label">Gjennomføring</span>
        <h2>Hvordan programmet faktisk gjennomføres</h2>
        <p>Handelsdata, tempo og prognose ligger under verdiskapingen slik at investorperspektivet kommer først.</p>
      </div>

      <section className="buybackTwoCol">
        <article className="card cardStandard buybackDetail">
          <div className="cardHeader">
            <div><span className="label">Siste rapporterte uke</span><h3>Faktisk gjennomføring</h3></div>
            <span className="pill numeric">{dateLabel(latest?.trade_date)}</span>
          </div>
          <div className="buybackRows">
            <div><span>Kjøpte aksjer</span><strong className="numeric">{count(latest?.shares)}</strong></div>
            <div><span>Gjennomsnittlig kjøpskurs</span><strong className="numeric">{value(latest?.avg_price_nok, 2)} kr</strong></div>
            <div><span>Investert beløp</span><strong className="numeric">{value(latest?.amount_nok == null ? null : Number(latest.amount_nok) / 1_000_000, 2)} mill. kr</strong></div>
            <div><span>Markedsvolum i uken</span><strong className="numeric">{count(latest?.market_volume_shares)}</strong></div>
            <div><span>Otellos volumandel</span><strong className="numeric">{value(latest?.volume_share_pct, 2)} %</strong></div>
            <div><span>Safe Harbour-kapasitet</span><strong className="numeric">{count(latest?.safe_harbour_capacity_shares)}</strong></div>
            <div><span>Utnyttet av estimert kapasitet</span><strong className="numeric">{value(latest?.safe_harbour_utilization_pct, 1)} %</strong></div>
          </div>
        </article>

        <article className="card cardStandard buybackDetail forecastCard">
          <div className="cardHeader">
            <div><span className="label">{forecastPeriodLabel(forecast?.forecast_week)}</span><h3>Ukeprognose</h3></div>
            <span className={`buybackConfidence ${estimate?.confidence === "HIGH" ? "" : "warn"}`}>{forecast?.ready ? statusLabel(estimate?.confidence) : "VENTER"}</span>
          </div>
          {forecast?.ready ? (
            <>
          <div className="forecastPrimary">
            <span>Baseestimat</span>
            <strong className="numeric">{count(estimate?.base_case_shares)}</strong>
            <small className="numeric">
              {forecast?.forecast_week
                ? `${dateLabel(forecast.forecast_week.from)}–${dateLabel(forecast.forecast_week.to)}`
                : "Prognoseperiode ikke oppgitt"}
            </small>
          </div>
          <div className="forecastRange">
            <span>Lav</span><strong className="numeric">{count(estimate?.low_shares)}</strong>
            <div className="rangeLine">
              <span className="rangeEstimate" />
              <span className="rangeBase" style={{ left: `${basePosition}%` }} aria-label="Baseestimat" />
            </div>
            <span>Høy</span><strong className="numeric">{count(estimate?.high_shares)}</strong>
          </div>
          <div className="buybackRows compactRows">
            <div><span>ADV20 fra råvolum</span><strong className="numeric">{count(volume?.adv20_shares)}</strong></div>
            <div><span>ADV20 brukt i prognosen</span><strong className="numeric">{count(volume?.forecast_adv20_shares ?? volume?.adv20_shares)}</strong></div>
            <div><span>Kapasitet fra råvolum</span><strong className="numeric">{count(volume?.week_start_capacity_estimate_shares)}</strong></div>
            <div><span>Makspris ved prognosetidspunkt</span><strong className="numeric">{value(price?.program_cap_nok, 2)} kr</strong></div>
            <div><span>Avstand til maks kjøpspris</span><strong className="numeric">{percentage(headroom, 1)}</strong></div>
          </div>
          <p className="accuracyNote">
            Nyere kjøpsuker teller mest. Ekstreme volumdager dempes i prognosen.
            {(volume?.volume_outlier_days ?? 0) > 0 && ` ${volume?.volume_outlier_days} volumdager er dempet; volumgrunnlaget er redusert med ${value(volume?.volume_adjustment_pct, 1)} %.`}
            {" "}Intervallet bygger på de siste ukenes prognosefeil.
            {" "}Prognosen er låst til siste avsluttede børsuke ({dateLabel(forecast.forecast_as_of_date)}).
            Ny prognose kommer først når neste ukes sluttvolum er registrert.
          </p>
            </>
          ) : (
            <div className="forecastPrimary">
              <strong>Venter på komplett ukesvolum</strong>
              <small>
                Ingen foreløpig prognose vises.
                {forecast?.forecast_week?.from
                  ? ` Neste prognoseperiode: ${dateLabel(forecast.forecast_week.from)}–${dateLabel(forecast.forecast_week.to)}.`
                  : ""}
              </small>
              <p className="accuracyNote">
                Ny ukeprognose publiseres først etter ukens siste børsdag, når
                alle volumdata er registrert. Siste mottatte volumdato: {dateLabel(forecast?.volume_through)}.
              </p>
            </div>
          )}
        </article>
      </section>

      <BuybackForecastArchive/>
      <section className="card cardStandard buybackDetail accuracyCard buybackAccuracyFullWidth">
        <div className="cardHeader"><div><h3>Hvor godt treffer prognosen?</h3></div></div>
        <div className="accuracyGrid">
          <div><span>Uker testet</span><strong className="numeric">{metrics?.weeks ?? 0}</strong></div>
          <div><span>Medianfeil</span><strong className="numeric">{value(metrics?.median_ape_pct, 1)} %</strong></div>
          <div><span>Vektet feil</span><strong className="numeric">{value(metrics?.wmape_pct, 1)} %</strong></div>
          <div><span>Innen ±10 %</span><strong className="numeric">{value(metrics?.within_10_pct, 0)} %</strong></div>
          <div><span>Innen ±20 %</span><strong className="numeric">{value(metrics?.within_20_pct, 0)} %</strong></div>
        </div>
        <BuybackBacktestChart weeks={weeks}/>
        <p className="accuracyNote">
          Historisk modelltest beregnet på nytt med dagens datagrunnlag. Hver uke bruker tidligere volum og kjøpsuker,
          samt planlagte børsdager. Tallene er ikke arkiverte, opprinnelige prognoser.
          {data.backtest?.legacy_metrics?.wmape_pct != null && ` Tidligere modell på samme grunnlag: ${value(data.backtest.legacy_metrics.wmape_pct, 1)} % vektet feil.`}
        </p>
      </section>

      <section className="card cardStandard buybackHistory">
        <div className="cardHeader">
          <div><span className="label">Historisk modelltest mot faktisk</span><h3>Siste modellerte uker</h3></div>
          <span className="pill muted numeric">{weeks.length} UKER</span>
        </div>
        {weeks.length ? (
          <>
            <p className="buybackTableHint">Sveip sidelengs for å se alle tilbakekjøpstallene.</p>
            <div className="buybackTableWrap">
            <table className="buybackTable">
              <thead>
                <tr>
                  <th>Uke</th>
                  <th>Faktisk</th>
                  <th>Prognose</th>
                  <th>Tidligere modell</th>
                  <th>Avvik</th>
                  <th>Volumandel</th>
                  <th>Safe Harbour-utnyttelse</th>
                </tr>
              </thead>
              <tbody>
                {weeks.map((week) => {
                  const error = week.forecast_error_pct;
                  return (
                    <tr key={week.period_end}>
                      <td className="numeric">{dateLabel(week.period_start)}–{dateLabel(week.period_end)}</td>
                      <td className="numeric">{count(week.actual_shares)}</td>
                      <td className="numeric">{count(Math.round(week.walk_forward_prediction_shares))}</td>
                      <td className="numeric">{count(week.legacy_prediction_shares == null ? null : Math.round(week.legacy_prediction_shares))}</td>
                      <td className={`numeric ${error == null ? "" : Math.abs(error) <= 10 ? "tableGood" : Math.abs(error) <= 20 ? "tableMid" : "tableBad"}`}>
                        {error == null ? "–" : `${error > 0 ? "+" : ""}${value(error, 1)} %`}
                      </td>
                      <td className="numeric">{value(week.actual_volume_share_pct, 1)} %</td>
                      <td className="numeric">{value(week.safe_harbour_utilization_pct, 1)} %</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            </div>
          </>
        ) : (
          <div className="buybackEmpty">Ikke nok historikk til å vise walk-forward-test ennå.</div>
        )}
        <div className="buybackMethodNote">{data.methodology_note}</div>
      </section>
      <BuybackProgramHistory data={programHistory} failed={programHistoryFailed}/>
    </div>
  );
}
