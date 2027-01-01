/** Source-aware risk gates for Bemobi Cash-page calculations. */

export type ReportedBemobiCash = {
  period?: string | null;
  cash_mbrl?: number | null;
  cash_quality?: string | null;
};
export type BemobiValuationNetCash = {
  net_cash_mbrl?: number | null;
  ev_anchor_period?: string | null;
  reported_balance_quarters?: Array<{
    period?: string | null;
    reported_net_debt_mbrl?: number | null;
  }>;
  source_quarters?: Array<{
    period?: string | null;
    reported_net_debt_mbrl?: number | null;
  }>;
};
export type BemobiDistribution = {
  booked?: boolean;
  type?: string | null;
  announcement_date?: string | null;
  ex_date?: string | null;
  gross_total_mbrl?: number | null;
  otello_treaty_net_mbrl?: number | null;
  withholding_rate_pct?: number | null;
  otello_withholding_rate_pct?: number | null;
  payment_date?: string | null;
  source_url?: string | null;
};

export function verifiedReportedCash(result: ReportedBemobiCash | null | undefined): number | null {
  const amount = result?.cash_mbrl;
  // This is a *validation gate*, not a replacement estimate. 2025/2026
  // mistakenly parsed as cash must never reach look-through or interest cards.
  if (
    amount == null || !Number.isFinite(amount) || amount < 10 || amount > 1500
    || result?.cash_quality === "REJECTED_IMPLAUSIBLE_CASH"
  ) return null;
  return amount;
}

export function currentPeriodNetCash(
  result: ReportedBemobiCash | null | undefined,
  valuation: BemobiValuationNetCash | null | undefined,
): { value: number | null; basis: "reported_quarter" | "current_anchor" | "unavailable" } {
  const period = result?.period?.trim();
  const cash = verifiedReportedCash(result);
  if (!period || cash == null) return { value: null, basis: "unavailable" };

  const currentReportedQuarter = (
    valuation?.reported_balance_quarters ?? valuation?.source_quarters
  )?.find((item) => item.period === period);
  const reportedDebt = currentReportedQuarter?.reported_net_debt_mbrl;
  if (reportedDebt != null && Number.isFinite(reportedDebt)) {
    const net = -reportedDebt;
    if (net >= 0 && net <= cash) return { value: net, basis: "reported_quarter" };
  }
  const anchorNet = valuation?.net_cash_mbrl;
  if (
    valuation?.ev_anchor_period === period
    && anchorNet != null && Number.isFinite(anchorNet)
    && anchorNet >= 0 && anchorNet <= cash
  ) return { value: anchorNet, basis: "current_anchor" };
  return { value: null, basis: "unavailable" };
}

/** Explain missing values without silently reusing an older balance-sheet anchor. */
export function netCashUnavailableReason(
  result: ReportedBemobiCash | null | undefined,
  valuation: BemobiValuationNetCash | null | undefined,
): string | null {
  if (currentPeriodNetCash(result, valuation).value != null) return null;
  const period = result?.period?.trim();
  if (!period || !/^[1-4]Q\d{2}$/.test(period)) return "Mangler oppgitt rapporteringskvartal.";
  if (verifiedReportedCash(result) == null) {
    return `Kontantbeholdningen for ${period} er ikke kildeverifisert.`;
  }
  const reported = (
    valuation?.reported_balance_quarters ?? valuation?.source_quarters
  )?.find((item) => item.period === period);
  if (reported?.reported_net_debt_mbrl != null) {
    return `Rapportert netto gjeld for ${period} må avstemmes mot kontantbeholdningen.`;
  }
  const older = valuation?.ev_anchor_period && valuation.ev_anchor_period !== period
    ? ` Eldre anker fra ${valuation.ev_anchor_period} brukes ikke.`
    : "";
  return `Mangler verifiserte CVM-gjeldsposter for ${period}.${older}`;
}

export function reportedQ3Jcp(distribution: BemobiDistribution | null | undefined): number | null {
  const gross = distribution?.gross_total_mbrl;
  // Q3 2026 announcement/ex-date falls in Q4 2026, following 30 Sep results.
  // Read confirmed corporate actions, never the older 16.19m TJLP projection.
  if (
    distribution?.type !== "JCP"
    || !distribution?.announcement_date?.startsWith("2026-11-")
    || !distribution?.ex_date?.startsWith("2026-11-")
    || gross == null || !Number.isFinite(gross) || gross <= 0 || gross >= 200
  ) return null;
  return gross;
}

export type CapitalEvent = Pick<BemobiDistribution, "type" | "ex_date" | "payment_date" | "source_url"> & {
  gross_mbrl?: number | null;
};

/** Velg det enkelte vedtaket, ikke bare siste utdeling. Avvis duplikater. */
export function jcp2026Quarter(
  distributions: BemobiDistribution[] | null | undefined,
  latest: BemobiDistribution | null | undefined,
  quarter: 1 | 2 | 3 | 4,
  events?: CapitalEvent[] | null,
): BemobiDistribution | null {
  const rows = distributions ?? (latest ? [latest] : []);
  const ex = ["2026-05-18", "2026-08-17", "2026-11-18", "2026-12-17"][quarter - 1];
  const matching = rows.filter(item => item.type === "JCP" && item.ex_date === ex);
  // Older snapshots may carry only the second half in the dedicated list.
  // Never bypass a duplicate or invalid decision with a different source.
  if (matching.length > 1) return null;
  const history = events?.filter(row => row.type === "JCP" && row.ex_date === ex);
  const fallback = !matching.length && history?.length === 1 ? history[0] : null;
  const item: BemobiDistribution = fallback ? { ...fallback, gross_total_mbrl: fallback.gross_mbrl } : matching[0];
  if (!item) return null;
  const gross = item.gross_total_mbrl;
  const month = ex.slice(0, 8);
  if ((!fallback && quarter !== 1 && !item.announcement_date?.startsWith(month)) || !item.source_url
    || gross == null || !Number.isFinite(gross) || gross <= 0 || gross >= 200) return null;
  return item;
}

export function jcpStatus(action: BemobiDistribution | null, asOf?: string | null) {
  if (!action) return "Avventer";
  if (!asOf || !action.payment_date || action.payment_date > asOf) return "Annonsert";
  return action.booked ? "Utbetalt" : "Ikke bekreftet";
}
