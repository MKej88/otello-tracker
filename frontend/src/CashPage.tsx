import { CashHistory, Matrix, Simulator, Waterfall } from "./CashAnalysis";
import { useEffect, useMemo, useState } from "react";
import { fetchPreloadedJson } from "./navigationDataPreload";
import LoadingPlaceholder from "./LoadingPlaceholder";
import ResourceNotice from "./ResourceNotice";
import { formatDate, formatInteger, formatNumber } from "./uiFormat";
import { usePageUpdate } from "./pageUpdateStatus";
import { currentPeriodNetCash, netCashUnavailableReason, jcp2026Quarter, verifiedReportedCash, type BemobiDistribution } from "./bemobiCashQuality";
import { isCompletedBuybackProgram, type BuybackProgramCompletion } from "./buybackProgramCompletion";
import { cashCapacityShares } from "./buybackAnalysisModel";
import "./cash-page.css";

type Summary = {
  ready: boolean;
  data_status?: string;
  as_of_date?: string | null;
  nav_per_share?: number | null;
  otec_price?: number | null;
  shares_outstanding?: number | null;
  cash_quality?: string | null;
  cash_calibration_quality?: string | null;
};

type BemobiDashboard = {
  ready: boolean;
  market?: {
    brl_nok?: number | null;
    brl_nok_date?: string | null;
  };
  otello?: {
    ownership_pct?: number | null;
  };
  valuation?: {
    net_cash_mbrl?: number | null;
    ev_anchor_period?: string | null;
    source_quarters?: Array<{ period?: string | null; reported_net_debt_mbrl?: number | null }>;
    reported_balance_quarters?: Array<{ period?: string | null; reported_net_debt_mbrl?: number | null }>;
  };
  latest_result?: {
    period?: string | null;
    period_end?: string | null;
    cash_mbrl?: number | null;
    cash_quality?: string | null;
    source_url?: string | null;
    adjusted_net_income_mbrl?: number | null;
    ebitda_less_capex_mbrl?: number | null;
    cash_conversion_pct?: number | null;
  };
  jcp_2026_distributions?: BemobiDistribution[] | null;
  latest_distribution?: {
    type?: string | null;
    announcement_date?: string | null;
    ex_date?: string | null;
    gross_total_mbrl?: number | null;
    source_url?: string | null;
  } | null;
  distribution_estimate?: {
    ready?: boolean;
    reason?: string | null;
    missing_periods?: string[] | null;
    latest_result_period?: string | null;
    period?: string | null;
    ttm_end_period?: string | null;
    reported_net_income_ttm_mbrl?: number | null;
    payout_policy_pct?: number | null;
    policy_year?: number | null;
    policy_is_current?: boolean | null;
    estimated_total_distribution_mbrl?: number | null;
    otello_distribution_share_pct?: number | null;
    otello_gross_mbrl?: number | null;
    otello_gross_mnok?: number | null;
    otello_gross_per_otec_share_nok?: number | null;
    brl_nok?: number | null;
    ordinary_dividend_withholding_rate_pct?: number | null;
    jcp_withholding_rate_pct?: number | null;
    otello_net_dividend_mnok?: number | null;
    otello_net_jcp_mnok?: number | null;
    otello_net_dividend_per_otec_share_nok?: number | null;
    otello_net_jcp_per_otec_share_nok?: number | null;
    methodology_note?: string | null;
  };
};

type BuybackDashboard = {
  ready: boolean;
  program?: BuybackProgramCompletion & {
    remaining_shares?: number | null;
    max_price_nok?: number | null;
    cash_spent_nok?: number | string | null;
    progress_pct?: number | null;
  };
  shares?: {
    outstanding_shares?: number | null;
  };
};

type EconomicDashboard = {
  ready: boolean;
  as_of_date?: string | null;
  cash_bridge?: {
    report_date?: string | null;
    reported_cash_mnok?: number | null;
    estimated_cash_mnok?: number | null;
    cash_per_share_nok?: number | null;
    change_since_report_mnok?: number | null;
    movements?: Array<{
      key: string;
      label: string;
      amount_mnok?: number | null;
    }>;
  };
};

const AUTO_REFRESH_MS = 2 * 60 * 1000;
const INTEREST_SENSITIVITY_RATE_PCT = 14.25;
const JCP_WITHHOLDING_RATE_PCT = 15;
const JCP_1Q26_ACTUAL_MBRL = 16.0;
const JCP_2Q26_ACTUAL_MBRL = 16.0;
const JCP_4Q26_ESTIMATE_MBRL = 16.0;

async function fetchJson<T>(url: string): Promise<T> {
  const response = await fetch(url, { headers: { Accept: "application/json" } });
  if (!response.ok) throw new Error(`API-feil ${response.status} for ${url}`);
  return response.json() as Promise<T>;
}

function finite(input: number | string | null | undefined) {
  if (input == null || input === "") return null;
  const numeric = Number(input);
  return Number.isFinite(numeric) ? numeric : null;
}

function moneyM(input: number | null | undefined, digits = 1) {
  return input == null || !Number.isFinite(input)
    ? "–"
    : `${formatNumber(input, digits)} mill. kr`;
}

function signedMoneyM(input: number | null | undefined, digits = 1) {
  if (input == null || !Number.isFinite(input)) return "–";
  const sign = input > 0 ? "+" : input < 0 ? "−" : "";
  return `${sign}${formatNumber(Math.abs(input), digits)} mill. kr`;
}

function movementTone(input: number | null | undefined) {
  if (input == null || !Number.isFinite(input) || input === 0) return "";
  return input > 0 ? "positive" : "negative";
}

function pct(input: number | null | undefined, digits = 1) {
  return input == null || !Number.isFinite(input)
    ? "–"
    : `${formatNumber(input, digits)} %`;
}

function statusLabel(input?: string | null) {
  const labels: Record<string, string> = {
    REPORTED: "RAPPORTERT",
    ANCHORED_ESTIMATE: "ANKRET ESTIMAT",
    FORECAST_PARTIAL: "DELVIS PROGNOSE",
    ANCHORED: "ANKRET",
    HIGH_RESIDUAL: "HØYT RESTLEDD",
    GOOD: "GOD",
    HIGH: "HØY",
    MEDIUM: "MIDDELS",
    LOW: "LAV",
    UNKNOWN: "UKJENT",
  };
  if (!input) return "UKJENT";
  return labels[input.toUpperCase()] ?? input;
}

export default function CashPage() {
  const [summary, setSummary] = useState<Summary | null>(null);
  const [bemobi, setBemobi] = useState<BemobiDashboard | null>(null);
  const [economic, setEconomic] = useState<EconomicDashboard | null>(null);
  const [buyback, setBuyback] = useState<BuybackDashboard | null>(null);
  const [coreFailed, setCoreFailed] = useState(false);
  const [partialFailed, setPartialFailed] = useState(false);
  const [bufferM, setBufferM] = useState(30);
  const [priceAssumption, setPriceAssumption] = useState<number | null>(null);
  usePageUpdate(economic?.as_of_date ?? summary?.as_of_date, "daily");

  useEffect(() => {
    let active = true;

    const loadCore = async (initial = false) => {
      const request = initial ? fetchPreloadedJson : fetchJson;
      const summaryRequest = request<Summary>("/api/dashboard/summary");
      const bemobiRequest = request<BemobiDashboard>("/api/bemobi/dashboard");
      const economicRequest = request<EconomicDashboard>("/api/dashboard/economic");

      // Publish each independent response immediately. Waiting for the slowest
      // endpoint made even the already available Otello cash figure invisible.
      void summaryRequest.then((result) => {
        if (!active) return;
        setSummary(result);
        setPriceAssumption((current) => current ?? result.otec_price ?? null);
      }, () => undefined);
      void bemobiRequest.then((result) => {
        if (active) setBemobi(result);
      }, () => undefined);
      void economicRequest.then((result) => {
        if (active) setEconomic(result);
      }, () => undefined);

      const [summaryResult, bemobiResult, economicResult] = await Promise.allSettled([
        summaryRequest,
        bemobiRequest,
        economicRequest,
      ]);

      if (!active) return;

      setCoreFailed(
        summaryResult.status === "rejected" ||
        bemobiResult.status === "rejected" ||
        economicResult.status === "rejected",
      );
    };

    const loadBuyback = async (initial = false) => {
      const request = initial ? fetchPreloadedJson : fetchJson;
      try {
        const result = await request<BuybackDashboard>("/api/buybacks/dashboard");
        if (!active) return;
        setBuyback(result);
        setPartialFailed(false);
      } catch {
        if (active) setPartialFailed(true);
      }
    };

    // Buyback-data enriches kalkulatoren, men er ikke nødvendig for å vise
    // kontantbeholdningen. Ikke la dette endepunktet forsinke kjerneinnholdet.
    void loadCore(true);
    void loadBuyback(true);
    const timer = window.setInterval(() => {
      void loadCore();
      void loadBuyback();
    }, AUTO_REFRESH_MS);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, []);

  const metrics = useMemo(() => {
    const cashBridge = economic?.cash_bridge;
    const directCashM = cashBridge?.estimated_cash_mnok ?? null;
    const ownershipPct = bemobi?.otello?.ownership_pct ?? null;
    const ownership = ownershipPct == null ? null : ownershipPct / 100;
    const bemobiCashMbrl = verifiedReportedCash(bemobi?.latest_result);
    const brlNok = bemobi?.market?.brl_nok ?? null;
    const bemobiLookthroughMbrl =
      bemobiCashMbrl == null || ownership == null ? null : bemobiCashMbrl * ownership;
    const bemobiLookthroughMnok =
      bemobiLookthroughMbrl == null || brlNok == null
        ? null
        : bemobiLookthroughMbrl * brlNok;
    const combinedM =
      directCashM == null || bemobiLookthroughMnok == null
        ? null
        : directCashM + bemobiLookthroughMnok;
    const shares = summary?.shares_outstanding ?? buyback?.shares?.outstanding_shares ?? null;
    const directPerShare = cashBridge?.cash_per_share_nok ?? null;
    const combinedPerShare =
      combinedM == null || shares == null || shares <= 0
        ? null
        : combinedM * 1_000_000 / shares;
    const navTotalM =
      summary?.nav_per_share == null || shares == null
        ? null
        : summary.nav_per_share * shares / 1_000_000;
    const combinedPctNav =
      combinedM == null || navTotalM == null || navTotalM <= 0
        ? null
        : combinedM / navTotalM * 100;

    return {
      directCashM,
      ownershipPct,
      bemobiCashMbrl,
      bemobiLookthroughMbrl,
      bemobiLookthroughMnok,
      combinedM,
      shares,
      directPerShare,
      combinedPerShare,
      combinedPctNav,
      brlNok,
    };
  }, [summary, bemobi, economic, buyback]);

  const completedBuyback = buyback?.ready === true && isCompletedBuybackProgram(buyback.program);
  const remainingMandate = buyback?.ready ? buyback.program?.remaining_shares ?? null : null;
  const buybackCalc = useMemo(() => {
    if (completedBuyback || remainingMandate == null) return null;
    const directCashM = metrics.directCashM;
    const shares = metrics.shares;
    const navPerShare = summary?.nav_per_share ?? null;
    const price = priceAssumption ?? summary?.otec_price ?? null;
    if (
      directCashM == null ||
      shares == null ||
      shares <= 0 ||
      navPerShare == null ||
      navPerShare <= 0 ||
      price == null ||
      price <= 0
    ) {
      return null;
    }

    const buffer = Math.min(Math.max(bufferM, 0), directCashM);
    const financialCapacityShares = cashCapacityShares(directCashM, buffer, price);
    const programMaxPrice = buyback?.program?.max_price_nok ?? null;
    const priceAllowed = programMaxPrice == null || price <= programMaxPrice;
    const mandateLimited = Math.max(0, remainingMandate) < financialCapacityShares;
    const sharesBought = !priceAllowed
      ? 0
      : Math.min(financialCapacityShares, Math.max(0, remainingMandate));
    const spendM = sharesBought * price / 1_000_000;
    const cashAfterM = Math.max(0, directCashM - spendM);
    const cashAboveBufferM = cashAfterM - buffer;
    const outstandingAfter = Math.max(1, shares - sharesBought);
    const navTotalM = navPerShare * shares / 1_000_000;
    const navAfterM = navTotalM - spendM;
    const navAfterPerShare = navAfterM * 1_000_000 / outstandingAfter;
    const accretionPct = (navAfterPerShare / navPerShare - 1) * 100;
    const discountToNavPct = (1 - price / navPerShare) * 100;
    const limitingFactor = !priceAllowed ? "PRICE" : mandateLimited ? "MANDATE" : "CASH";

    return {
      buffer,
      financialCapacityShares,
      remainingMandate,
      sharesBought,
      spendM,
      cashAfterM,
      cashAboveBufferM,
      navBeforePerShare: navPerShare,
      navAfterPerShare,
      accretionPct,
      discountToNavPct,
      limitingFactor,
      price,
    };
  }, [metrics, summary, buyback, bufferM, priceAssumption, completedBuyback, remainingMandate]);

  if (coreFailed && (!summary || !bemobi || !economic)) {
    return (
      <ResourceNotice kind="error">
        Kunne ikke hente cash- og kapitalallokeringsdata. Prøv å laste siden på nytt.
      </ResourceNotice>
    );
  }

  if (!summary || !bemobi || !economic) {
    if (economic) {
      return (
        <section className="card" aria-busy="true">
          <span className="label">OTELLO-CASH</span>
          <strong className="numeric">{moneyM(economic.cash_bridge?.estimated_cash_mnok)}</strong>
          <p>Estimert per {formatDate(economic.as_of_date)}.</p>
          <LoadingPlaceholder variant="text" label="Henter Bemobi- og markedsdata for resten av analysen" />
        </section>
      );
    }
    return <LoadingPlaceholder className="loadingPlaceholderPage" label="Laster cash- og kapitalallokeringsdata" />;
  }

  const cashAsOfDate = economic.as_of_date ?? summary.as_of_date;
  const cashBridge = economic.cash_bridge;
  const directShare = metrics.combinedM && metrics.directCashM != null
    ? metrics.directCashM / metrics.combinedM * 100
    : null;
  const indirectShare = directShare == null ? null : 100 - directShare;
  const netCash = currentPeriodNetCash(bemobi.latest_result, bemobi.valuation);
  const interestProxyMbrl =
    metrics.bemobiCashMbrl == null
      ? null
      : metrics.bemobiCashMbrl * INTEREST_SENSITIVITY_RATE_PCT / 100;
  const interestProxyOtecMnok =
    interestProxyMbrl == null || metrics.ownershipPct == null || metrics.brlNok == null
      ? null
      : interestProxyMbrl * metrics.ownershipPct / 100 * metrics.brlNok;
  const maxBuffer = Math.max(50, Math.ceil(metrics.directCashM ?? 50));
  const maxPrice = Math.max(30, Math.ceil((summary.otec_price ?? 15) * 1.8));
  const programSpent = finite(buyback?.program?.cash_spent_nok);
  const programSpentMnok = programSpent == null ? null : Math.abs(programSpent) / 1_000_000;
  const buybackConstraintLabel = buybackCalc?.limitingFactor === "MANDATE"
    ? "MANDAT"
    : buybackCalc?.limitingFactor === "PRICE"
      ? "KURS"
      : "CASH";
  const buybackConstraintTitle = buybackCalc?.limitingFactor === "MANDATE"
    ? "Dagens mandat begrenser tilbakekjøpet"
    : buybackCalc?.limitingFactor === "PRICE"
      ? "Valgt kjøpskurs er over programmets makspris"
      : "Tilgjengelig cash begrenser tilbakekjøpet";

  const distribution = bemobi.distribution_estimate;
  const distributionSharePct = distribution?.otello_distribution_share_pct ?? metrics.ownershipPct;
  const distributionBrlNok = distribution?.brl_nok ?? metrics.brlNok;

  const jcpEstimate = (bemobiGrossMbrl: number | null) => {
    const grossOtecMbrl = distributionSharePct == null || bemobiGrossMbrl == null
      ? null
      : bemobiGrossMbrl * distributionSharePct / 100;
    const netOtecMbrl = grossOtecMbrl == null
      ? null
      : grossOtecMbrl * (1 - JCP_WITHHOLDING_RATE_PCT / 100);
    const netOtecMnok = netOtecMbrl == null || distributionBrlNok == null
      ? null
      : netOtecMbrl * distributionBrlNok;
    return { netOtecMnok };
  };

  const q3Action = jcp2026Quarter(bemobi.jcp_2026_distributions, bemobi.latest_distribution, 3);
  const q4Action = jcp2026Quarter(bemobi.jcp_2026_distributions, bemobi.latest_distribution, 4);
  const jcp3QGrossMbrl = q3Action?.gross_total_mbrl ?? null;
  const jcp4QGrossMbrl = q4Action?.gross_total_mbrl ?? JCP_4Q26_ESTIMATE_MBRL;
  // Bruk vedtakets egen beregnede netto, ikke dagens utdelingsandel på historiske vedtak.
  const announcedNet = (action: BemobiDistribution | null) => {
    const net = action?.otello_treaty_net_mbrl;
    return net != null && Number.isFinite(net) && net >= 0 && distributionBrlNok != null
      ? net * distributionBrlNok : null;
  };
  const jcp3Q = { netOtecMnok: announcedNet(q3Action) };
  const jcp4Q = q4Action ? { netOtecMnok: announcedNet(q4Action) } : jcpEstimate(jcp4QGrossMbrl);
  const jcp2H26GrossMbrl = jcp3QGrossMbrl == null
    ? null : jcp3QGrossMbrl + jcp4QGrossMbrl;
  const jcp2H26NetOtecMnok =
    jcp3Q.netOtecMnok == null || jcp4Q.netOtecMnok == null
      ? null
      : jcp3Q.netOtecMnok + jcp4Q.netOtecMnok;
  const jcpFullYearGrossMbrl = jcp3QGrossMbrl == null
    ? null
    : JCP_1Q26_ACTUAL_MBRL + JCP_2Q26_ACTUAL_MBRL
      + jcp3QGrossMbrl + jcp4QGrossMbrl;

  const payments = [
    { quarter: 1, gross: JCP_1Q26_ACTUAL_MBRL, net: null, action: null },
    { quarter: 2, gross: JCP_2Q26_ACTUAL_MBRL, net: null, action: null },
    { quarter: 3, gross: jcp3QGrossMbrl, net: jcp3Q.netOtecMnok, action: q3Action },
    { quarter: 4, gross: jcp4QGrossMbrl, net: jcp4Q.netOtecMnok, action: q4Action },
  ];
  const tax = distribution?.ordinary_dividend_withholding_rate_pct ?? 10;
  const brl = (value?: number | null) => value == null ? "–" : `R$ ${formatNumber(value, 1)} mill.`;

  return (
    <div className="investorPage cashPage">
      <section className="card cardPrimary cashHero">
        <h2>Hvor mye kan Otello disponere?</h2>
        <div className="cashHeroMeta">
          <span className="pill">OTEC + BMOB3</span>
          <span className="numeric">OTEC-estimat {formatDate(cashAsOfDate)}</span>
          <span className="numeric">Bemobi-balanse {formatDate(bemobi.latest_result?.period_end)}</span>
        </div>
      </section>

      {coreFailed && (
        <ResourceNotice kind="error">
          Ny oppdatering av hoveddata feilet. Siden viser sist vellykket hentede data.
        </ResourceNotice>
      )}
      {partialFailed && (
        <ResourceNotice>
          Tilbakekjøpsdata er midlertidig utilgjengelige. Cash- og Bemobi-tall vises fortsatt.
        </ResourceNotice>
      )}

      {metrics.bemobiCashMbrl == null && (
        <ResourceNotice kind="error">
          Bemobis rapporterte kontantbeholdning for {bemobi.latest_result?.period ?? "siste kvartal"}
          er ikke kildeverifisert. Indirekte cash, look-through-andel og renteanslag
          er derfor skjult for å unngå misvisende tall. Otellos direkte kontanter påvirkes ikke.
        </ResourceNotice>
      )}

      <section className="cashKpiGrid">
        <article className="card cardPrimary cashKpi cashKpiEmphasis">
          <span className="label">OTEC direkte cash</span>
          <strong className="numeric">{moneyM(metrics.directCashM)}</strong>
          <small className="numeric">{formatNumber(metrics.directPerShare, 2)} kr per OTEC-aksje</small>
        </article>
        <article className="card cardPrimary cashKpi">
          <span className="label">Bemobi look-through cash</span>
          <strong className="numeric">{moneyM(metrics.bemobiLookthroughMnok)}</strong>
          <small className="numeric">
            R$ {formatNumber(metrics.bemobiLookthroughMbrl, 1)}m · {formatNumber(metrics.ownershipPct, 2)} % eierandel
          </small>
        </article>
        <article className="card cardPrimary cashKpi">
          <span className="label">Samlet look-through cash</span>
          <strong className="numeric">{moneyM(metrics.combinedM)}</strong>
          <small className="numeric">{formatNumber(metrics.combinedPerShare, 2)} kr per OTEC-aksje</small>
        </article>
        <article className="card cardPrimary cashKpi">
          <span className="label">Cash som andel av NAV</span>
          <strong className="numeric">{pct(metrics.combinedPctNav)}</strong>
          <small>Direkte + indirekte cash mot dagens NAV</small>
        </article>
      </section>

      <section className="cashMainGrid">
        <article className="card cardStandard cashModelCard">
          <div className="cardHeader">
            <div>
              <span className="label">OTELLO CASH-MODELL</span>
              <h2>Estimert cash i dag</h2>
            </div>
            <span className="pill">{statusLabel(summary.cash_quality)}</span>
          </div>
          <div className="cashModelValue">
            <strong className="numeric">{moneyM(metrics.directCashM)}</strong>
            <span className="numeric">per {formatDate(cashAsOfDate)}</span>
          </div>
          <strong className="estimatedCashPerShare numeric">
            {metrics.directPerShare == null || !Number.isFinite(metrics.directPerShare)
              ? "–"
              : `${formatNumber(metrics.directPerShare, 2)} kr / OTEC-aksje`}
          </strong>
          <Waterfall start={cashBridge?.reported_cash_mnok} end={metrics.directCashM} movements={cashBridge?.movements} />
          <div className="cashBridgeRows">
            <div>
              <span>Rapportert kontantbeholdning</span>
              <strong className="numeric">{moneyM(cashBridge?.reported_cash_mnok)}</strong>
            </div>
            {(cashBridge?.movements ?? []).map((movement) => (
              <div key={movement.key}>
                <span>{movement.label}</span>
                <strong className={`numeric ${movementTone(movement.amount_mnok)}`}>
                  {signedMoneyM(movement.amount_mnok)}
                </strong>
              </div>
            ))}
            <div className="cashBridgeChange">
              <span>Endring siden siste rapport</span>
              <strong className={`numeric ${movementTone(cashBridge?.change_since_report_mnok)}`}>
                {signedMoneyM(cashBridge?.change_since_report_mnok)}
              </strong>
            </div>
          </div>
          <small className="estimatedCashFootnote numeric">
            Siste rapporterte kontantbeholdning: {formatDate(cashBridge?.report_date)}
          </small>
        </article>
        <Simulator cash={metrics.directCashM} shares={metrics.shares} nav={summary.nav_per_share} price={summary.otec_price} />
      </section>
        <article className="card cardStandard cashCompositionCard">
          <div className="cardHeader">
            <div>
              <span className="label">KONTANTSTRUKTUR</span>
              <h2>Direkte versus indirekte cash</h2>
            </div>
            <span className="pill">LOOK-THROUGH</span>
          </div>
          {metrics.combinedM != null && (
            <div className="cashSplitBar" aria-label="Fordeling direkte og indirekte cash">
              <span className="cashSplitDirect" style={{ width: `${directShare ?? 0}%` }} />
              <span className="cashSplitIndirect" style={{ width: `${indirectShare ?? 0}%` }} />
            </div>
          )}
          <div className="cashLegendRows">
            <div>
              <span><i className="cashLegendSwatch direct" />Otello disponerer direkte</span>
              <strong className="numeric">{moneyM(metrics.directCashM)}</strong>
              <small className="numeric">{pct(directShare)} av look-through cash</small>
            </div>
            <div>
              <span><i className="cashLegendSwatch indirect" />Bundet i Bemobi</span>
              <strong className="numeric">{moneyM(metrics.bemobiLookthroughMnok)}</strong>
              <small className="numeric">{pct(indirectShare)} av look-through cash</small>
            </div>
          </div>
          <p className="cashNote">
            Bemobi-andelen er økonomisk look-through-verdi, ikke kontanter Otello kan disponere før Bemobi faktisk distribuerer kapitalen.
            Den inngår også i markedsverdien av Bemobi-aksjene og må ikke legges til NAV på nytt.
          </p>
        </article>

      <CashHistory date={cashAsOfDate} report={cashBridge?.report_date}
        estimate={metrics.directCashM} perStock={metrics.directPerShare} />


      <section className="cashMainGrid cashSummaryPair">
        <article className="card cardStandard cashEngineCard">
          <div className="cardHeader">
            <h2>Bemobi i tall</h2>
            <span className="pill">{bemobi.latest_result?.period ?? "Periode ukjent"}</span>
          </div>
          <dl className="cashFacts">
            <div><dt>Kontanter</dt><dd>{brl(metrics.bemobiCashMbrl)}</dd></div>
            <div><dt>Netto kontanter</dt><dd>{brl(netCash.value)}</dd></div>
            <div><dt>EBITDA − investeringer</dt><dd>{brl(bemobi.latest_result?.ebitda_less_capex_mbrl)}</dd></div>
            <div><dt>Kontantkonvertering</dt><dd>{pct(bemobi.latest_result?.cash_conversion_pct)}</dd></div>
          </dl>
          <p className="cashNote">Rapportert per {formatDate(bemobi.latest_result?.period_end)}.
            {netCash.value == null && <> {netCashUnavailableReason(bemobi.latest_result, bemobi.valuation)}</>}
          </p>
          <div className="cashDistributionHeadline">
            <span>Otellos indirekte andel av kontantene</span>
            <strong>{moneyM(metrics.bemobiLookthroughMnok)}</strong>
            <small>Eierandel {pct(metrics.ownershipPct, 2)} · Inngår i verdien av Bemobi</small>
          </div>
        </article>

        <article className="card cardStandard cashDistributionCard">
          <div className="cardHeader">
            <h2>Utbyttemodell</h2><span className="pill">Estimat</span>
          </div>
          <dl className="cashFacts">
            <div><dt>Nettoresultat siste 12 måneder</dt><dd>{brl(distribution?.reported_net_income_ttm_mbrl)}</dd></div>
            <div><dt>Utdelingsgrad {distribution?.policy_year}</dt><dd>{pct(distribution?.payout_policy_pct, 0)}</dd></div>
            <div><dt>Otellos distribusjonsandel</dt><dd>{pct(distribution?.otello_distribution_share_pct, 2)}</dd></div>
            <div><dt>Kildeskatt på utbytte</dt><dd>{pct(tax, 1)}</dd></div>
          </dl>
          <details className="cashBreakdown">
            <summary>Se beregning før skatt</summary>
            <dl className="cashFacts">
              <div><dt>Samlet utdeling</dt><dd>{brl(distribution?.estimated_total_distribution_mbrl)}</dd></div>
              <div><dt>Brutto til Otello</dt><dd>{brl(distribution?.otello_gross_mbrl)}</dd></div>
              <div><dt>BRL/NOK</dt><dd>{formatNumber(distributionBrlNok, 3)}</dd></div>
              <div><dt>Brutto i kroner</dt><dd>{moneyM(distribution?.otello_gross_mnok)}</dd></div>
            </dl>
          </details>
          {distribution?.ready === false && (
            <p className="cashNote" role="status">
              {distribution.reason === "reported_ttm_not_current"
                ? `Utbyttemodellen avventer oppdatert CVM-nettoresultat for ${distribution.latest_result_period ?? "siste rapporterte kvartal"}. Tidligere TTM brukes ikke.`
                : distribution.missing_periods?.length
                  ? `Mangler rapportert CVM-nettoresultat for ${distribution.missing_periods.join(", ")}. Verdiene vises når fire sammenhengende kvartaler er verifisert.`
                  : "Utbyttemodellen avventer fire sammenhengende kvartaler med kildeverifisert rapportert nettoresultat."}
            </p>
          )}

          <div className="cashDistributionHeadline">
            <span>Netto cash til Otello – utbytteforutsetning</span>
            <strong className="numeric">{moneyM(distribution?.otello_net_dividend_mnok)}</strong>
            <small className="numeric">{formatNumber(distribution?.otello_net_dividend_per_otec_share_nok, 2)} kr per OTEC-aksje</small>
          </div>
        </article>
      </section>

      <Matrix result={distribution?.reported_net_income_ttm_mbrl} share={distribution?.otello_distribution_share_pct}
        tax={tax} fx={distributionBrlNok} shares={metrics.shares} />

      <section className="card cardStandard cashDistributionCard cashPayments">
        <div className="cardHeader">
          <div>
            <span className="label">KVARTALSVISE RENTER PÅ EGENKAPITAL</span>
            <h2>Utbetalinger fra Bemobi i 2026</h2>
          </div>
          <span className="pill">15 % KILDESKATT</span>
        </div>
        <table aria-label="Renter på egenkapital i 2026">
          <thead><tr><th><span className="cashQuarter">Kvartal</span><span className="cashQuarterShort">Kv.</span></th><th>Status</th><th>Bemobi brutto</th><th>Estimert netto til Otello</th></tr></thead>
          <tbody>
            {payments.map(({ quarter, gross, net, action }) => {
              const estimated = quarter === 4 && !action;
              return <tr key={quarter}>
                <th scope="row">Q{quarter}</th>
                <td>
                  <span className={gross == null || estimated ? "cashPending" : "cashAnnounced"}>
                    {gross == null ? "Avventer" : estimated ? "Estimat" : "Annonsert"}
                  </span>
                  {action?.source_url && <a href={action.source_url} target="_blank" rel="noreferrer">Kilde Q{quarter}</a>}
                </td>
                <td>{brl(gross)}</td><td>{moneyM(net)}</td>
              </tr>;
            })}
          </tbody>
          <tfoot><tr><th scope="row" colSpan={2}>Q3 + Q4</th><td>{brl(jcp2H26GrossMbrl)}</td><td>{moneyM(jcp2H26NetOtecMnok)}</td></tr></tfoot>
        </table>
        <p className="cashNote">Utdelingene inngår i utbyttemodellen. Bankoppgjør er ikke bekreftet. Nettoanslaget dekker bare Q3 og Q4.</p>
        <details className="cashBreakdown">
          <summary>Årssum, skatt og betalingsdatoer</summary>
          <p>Bemobi brutto i 2026{!q4Action && " med estimert Q4"} · {brl(jcpFullYearGrossMbrl)}</p>
          <p>Distribusjonsandel {pct(distributionSharePct, 2)} · BRL/NOK {formatNumber(distributionBrlNok, 3)}</p>
          {payments.map(({ quarter, action }) => action && <p key={quarter}>
            Q{quarter} · Vedtatt {formatDate(action.announcement_date)} · Ex-dato {formatDate(action.ex_date)} · Betalingsdato {formatDate(action.payment_date)}
            {action.withholding_rate_pct != null && ` · Publisert standardskatt ${pct(action.withholding_rate_pct)}`}
          </p>)}
        </details>
      </section>

      <div className={completedBuyback ? "cashMainGrid cashSummaryPair" : "cashProgramStack"}>
        <article className="card cardStandard cashEngineCard">
          <div className="cardHeader"><h2>Renteinntekter</h2><span className="pill">Scenario</span></div>
          <div className="cashHighlights">
            <div><strong>{pct(INTEREST_SENSITIVITY_RATE_PCT, 2)}</strong>Modellrente</div>
            <div><strong>{brl(interestProxyMbrl)}</strong>Årlig renteinntekt</div>
          </div>
          <p className="cashNote">Beregnet på {brl(metrics.bemobiCashMbrl)} i kontanter. Otellos økonomiske andel er {moneyM(interestProxyOtecMnok)} ved uendret saldo og rente.</p>
        </article>

        {completedBuyback ? <section className="card cardStandard cashBuybackCard">
          <div className="cardHeader"><h2>Tilbakekjøpsprogram</h2><span className="pill positive">Fullført</span></div>
          <div className="cashHighlights">
            <div><strong>{moneyM(programSpentMnok)}</strong>Kapital brukt</div>
            <div><strong>0 aksjer</strong>Gjenstående mandat</div>
          </div>
          <p className="cashNote">Fullført {formatDate(buyback?.program?.completion_date)}.
            {buyback?.program?.max_price_nok != null && ` Historisk pristak ${formatNumber(buyback.program.max_price_nok, 2)} kr.`}
          </p>
      </section> : remainingMandate == null ? (
        buyback && <ResourceNotice kind="empty">Tilbakekjøpskalkulatoren krever et kjent gjenstående mandat.</ResourceNotice>
      ) : <section className="card cardStandard cashBuybackCard">
        <div className="cardHeader">
          <div>
            <span className="label">TILBAKEKJØPSKAPASITET</span>
            <h2>Hva kan Otello kjøpe tilbake – og hva gjør det med NAV?</h2>
          </div>
          <span className="pill">INTERAKTIV</span>
        </div>

        <div className={`cashBuybackConclusion ${buybackCalc?.limitingFactor === "PRICE" ? "warning" : ""}`}>
          <div>
            <span className="label">BEGRENSNING</span>
            <h3>{buybackConstraintTitle}</h3>
            <p>
              {buybackCalc?.limitingFactor === "MANDATE"
                ? `Med valgt cashnivå har Otello kapasitet til ${formatInteger(buybackCalc.financialCapacityShares)} aksjer, men dagens mandat har bare ${formatInteger(buybackCalc.remainingMandate)} aksjer igjen.`
                : buybackCalc?.limitingFactor === "PRICE"
                  ? `Valgt kjøpskurs på ${formatNumber(buybackCalc.price, 2)} kr er høyere enn programmets makspris på ${formatNumber(buyback?.program?.max_price_nok, 2)} kr. Kalkulatoren legger derfor til grunn null kjøp.`
                  : `Etter valgt minimumsnivå for cash kan Otello kjøpe inntil ${formatInteger(buybackCalc?.financialCapacityShares ?? null)} aksjer før kontantbufferen nås.`}
            </p>
          </div>
          <span className="pill cashConstraintPill">{buybackConstraintLabel}</span>
        </div>

        <div className="cashBuybackResults cashBuybackResultsPrimary">
          <div>
            <span>Gjenstående mandat</span>
            <strong className="numeric">{formatInteger(buybackCalc?.remainingMandate ?? null)}</strong>
            <small>aksjer i dagens program</small>
          </div>
          <div>
            <span>Cash nødvendig</span>
            <strong className="numeric">{moneyM(buybackCalc?.spendM)}</strong>
            <small className="numeric">
              {buybackCalc == null
                ? "–"
                : `for ${formatInteger(buybackCalc.sharesBought)} aksjer ved ${formatNumber(buybackCalc.price, 2)} kr`}
            </small>
          </div>
          <div>
            <span>Cash etter kjøp</span>
            <strong className="numeric">{moneyM(buybackCalc?.cashAfterM)}</strong>
            <small className="numeric">valgt minimum {formatNumber(buybackCalc?.buffer ?? bufferM, 0)} mill. kr</small>
          </div>
          <div className={buybackCalc != null && buybackCalc.accretionPct >= 0 ? "cashAccretion positive" : "cashAccretion negative"}>
            <span>Økning i NAV per aksje</span>
            <strong>
              {buybackCalc == null
                ? "–"
                : `${buybackCalc.accretionPct >= 0 ? "+" : ""}${formatNumber(buybackCalc.accretionPct, 2)} %`}
            </strong>
            <small className="numeric">
              {buybackCalc == null
                ? "–"
                : `${formatNumber(buybackCalc.navBeforePerShare, 2)} → ${formatNumber(buybackCalc.navAfterPerShare, 2)} kr`}
            </small>
          </div>
        </div>

        <div className="cashBuybackLayout cashBuybackLayoutSimplified">
          <div className="cashControls">
            <div className="cashBuybackSectionTitle">Forutsetninger</div>
            <label>
              <span><strong>Minimum cash Otello skal sitte igjen med</strong><em className="numeric">{formatNumber(bufferM, 0)} mill. kr</em></span>
              <input
                type="range"
                min="0"
                max={maxBuffer}
                step="5"
                value={Math.min(bufferM, maxBuffer)}
                onChange={(event) => setBufferM(Number(event.target.value))}
              />
            </label>
            <label>
              <span><strong>Kjøpskurs OTEC</strong><em className="numeric">{formatNumber(priceAssumption ?? summary.otec_price, 2)} kr</em></span>
              <input
                type="range"
                min="5"
                max={maxPrice}
                step="0.25"
                value={Math.min(Math.max(priceAssumption ?? summary.otec_price ?? 15, 5), maxPrice)}
                onChange={(event) => setPriceAssumption(Number(event.target.value))}
              />
            </label>
            <div className="cashAssumptionRows">
              <div><span>Dagens OTEC-kurs</span><strong className="numeric">{formatNumber(summary.otec_price, 2)} kr</strong></div>
              <div><span>Programmets makspris</span><strong className="numeric">{buyback?.program?.max_price_nok == null ? "–" : `${formatNumber(buyback.program.max_price_nok, 2)} kr`}</strong></div>
              <div><span>Allerede brukt på tilbakekjøp</span><strong className="numeric">{moneyM(programSpentMnok)}</strong></div>
              <div><span>Teoretisk cashkapasitet</span><strong className="numeric">{formatInteger(buybackCalc?.financialCapacityShares ?? null)} aksjer</strong></div>
            </div>
          </div>

          <div className="cashBuybackFlowCard">
            <div className="cashBuybackSectionTitle">Cashregnestykke</div>
            <div className="cashBuybackFlow">
              <div><span>Estimert OTEC-cash</span><strong className="numeric">{moneyM(metrics.directCashM)}</strong></div>
              <div className="cashBuybackFlowMinus"><span>− Cash brukt på kjøpet</span><strong className="numeric">{moneyM(buybackCalc?.spendM)}</strong></div>
              <div className="cashBuybackFlowTotal"><span>= Cash etter kjøp</span><strong className="numeric">{moneyM(buybackCalc?.cashAfterM)}</strong></div>
            </div>
            <div className="cashBuybackSecondaryFacts">
              <div>
                <span>Over valgt minimum</span>
                <strong className="numeric">{moneyM(buybackCalc?.cashAboveBufferM)}</strong>
              </div>
              <div>
                <span>Kjøpskurs mot NAV</span>
                <strong className="numeric">
                  {buybackCalc == null
                    ? "–"
                    : `${formatNumber(buybackCalc.price, 2)} vs. ${formatNumber(buybackCalc.navBeforePerShare, 2)} kr`}
                </strong>
                <small>
                  {buybackCalc == null
                    ? "–"
                    : `${formatNumber(Math.abs(buybackCalc.discountToNavPct), 1)} % ${buybackCalc.discountToNavPct >= 0 ? "under NAV" : "over NAV"}`}
                </small>
              </div>
            </div>
          </div>
        </div>

        <p className="cashNote">
          Kalkulatoren viser hva som faktisk kan kjøpes innen både tilgjengelig cash, valgt minimumsnivå, programmets makspris og gjenstående mandat. NAV-effekten er en matematisk sensitivitetsanalyse, ikke en prognose for faktiske tilbakekjøp.
        </p>
      </section>}

      </div>

      <details className="card cardStandard cashMethodCard cashBreakdown">
        <summary>Metode og datakilder</summary>
        <p className="cashNote">Otellos kontantmodell bygger på siste rapport og etterfølgende bevegelser. Bemobi-tall hentes fra kvartalsrapporter og selskapsmeldinger.</p>
          <div className="cashMethodGrid">
            <div><strong>Direkte cash</strong><span>Samme estimerte kontantbeholdning og cash per aksje som på Oversikt, hentet fra den økonomiske cash-bridgen.</span></div>
            <div><strong>Look-through cash</strong><span>Otellos eierandel av Bemobis siste rapporterte cash, omregnet med siste BRL/NOK i tracker.</span></div>
            <div><strong>Utbyttemodell</strong><span>TTM-resultat × gjeldende payout-policy × Otellos distribusjonsandel, der hovedscenarioet antar ordinært utbytte og {tax === 10 ? "10 % KILDESKATT" : pct(tax)} på ordinært utbytte.</span></div>
            <div><strong>Estimat for renter på egenkapital</strong><span>Renter på egenkapital vises separat med 15 % kildeskatt som timing/form på deler av samme payout, og skal ikke dobbelttelles mot utbyttemodellen.</span></div>
          </div>
      </details>
    </div>
  );
}
