const MILLION = 1_000_000;

export type Scenario = {
  bemobiPrice: number;
  brlNok: number;
  bemobiValueM: number;
  preOptionTotalM: number;
  navPerShare: number;
  optionSettlementM: number;
  discountPct: number | null;
  upsidePct: number | null;
};

export type ScenarioInputs = {
  currentBemobiPrice: number;
  currentBrlNok: number;
  holdingShares: number;
  otecPrice: number;
  sharesOutstanding: number;
  optionCount: number;
  strikeNok: number;
  currentPreOptionTotalM: number;
  currentBemobiValueM: number;
};

function settlementNavPerShare(
  preOptionTotalM: number,
  sharesOutstanding: number,
  optionCount: number,
  strikeNok: number,
) {
  const preOptionTotalNok = preOptionTotalM * MILLION;
  const navBefore = preOptionTotalNok / sharesOutstanding;
  if (optionCount <= 0 || navBefore <= strikeNok) {
    return { navPerShare: navBefore, optionSettlementM: 0 };
  }

  const navAfter = (preOptionTotalNok + optionCount * strikeNok)
    / (sharesOutstanding + optionCount);
  const settlementPerOption = Math.max(0, navAfter - strikeNok);
  return {
    navPerShare: navAfter,
    optionSettlementM: optionCount * settlementPerOption / MILLION,
  };
}

export function makeScenario(inputs: ScenarioInputs, bemobiPrice: number, brlNok: number): Scenario {
  const bemobiValueM = bemobiPrice * inputs.holdingShares * brlNok / MILLION;
  const preOptionTotalM = inputs.currentPreOptionTotalM
    + bemobiValueM
    - inputs.currentBemobiValueM;
  const settlement = settlementNavPerShare(
    preOptionTotalM,
    inputs.sharesOutstanding,
    inputs.optionCount,
    inputs.strikeNok,
  );
  const navPerShare = settlement.navPerShare;
  const discountPct = navPerShare > 0
    ? (1 - inputs.otecPrice / navPerShare) * 100
    : null;
  const upsidePct = inputs.otecPrice > 0
    ? (navPerShare / inputs.otecPrice - 1) * 100
    : null;

  return {
    bemobiPrice,
    brlNok,
    bemobiValueM,
    preOptionTotalM,
    navPerShare,
    optionSettlementM: settlement.optionSettlementM,
    discountPct,
    upsidePct,
  };
}

export type Point = { bemobiPrice: number; brlNok: number; discount: number };
export type HistoryValue = { date: string; value: number | null };

export function historicalSample(rows: HistoryValue[], end: string) {
  const last = Date.parse(end);
  return rows.filter(({ date, value }) => {
    const age = last - Date.parse(date);
    return age >= 0 && age <= 1095 * 86400000 && Number.isFinite(value);
  }).sort((a, b) => a.date.localeCompare(b.date));
}

export function percentile(values: number[], p: number) {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!sorted.length) return null;
  const index = (sorted.length - 1) * p;
  const base = Math.floor(index);
  return sorted[base] + (sorted[Math.ceil(index)] - sorted[base]) * (index - base);
}

export function presets(targets: number[], rates: number[], discounts: number[], spot: number) {
  const prices = targets.filter(v => v > 0);
  return ["Bear", "Base", "Bull"].map((name, i) => ({
    name,
    bemobiPrice: percentile(prices, i / 2),
    brlNok: i === 1 ? spot : percentile(rates, i === 0 ? .1 : .9),
    discount: percentile(discounts, [.9, .5, .1][i]),
  }));
}

export function impliedMarket(inputs: ScenarioInputs) {
  const { otecPrice, sharesOutstanding, optionCount, strikeNok, holdingShares } = inputs;
  const optionCost = optionCount * Math.max(0, otecPrice - strikeNok);
  const fixed = (inputs.currentPreOptionTotalM - inputs.currentBemobiValueM) * MILLION;
  const perHolding = (otecPrice * sharesOutstanding + optionCost - fixed) / holdingShares;
  return {
    price: perHolding > 0 ? perHolding / inputs.currentBrlNok : null,
    rate: perHolding > 0 ? perHolding / inputs.currentBemobiPrice : null,
  };
}

export function parsePoint(price: string, rate: string, discount: string): Point | null {
  const values = [price, rate, discount].map(s => s.trim().replace(",", "."));
  if (!values.every(s => /^-?\d+(\.\d+)?$/.test(s))) return null;
  const [b, r, d] = values.map(Number);
  if (!(b > 0 && r > 0 && b <= 1e6 && r <= 1e6 && d >= -1000 && d < 100)) return null;
  return { bemobiPrice: b, brlNok: r, discount: d };
}

export function sharedPoint(search: string) {
  const params = new URLSearchParams(search);
  return parsePoint(params.get("bmob") ?? "", params.get("fx") ?? "", params.get("discount") ?? "");
}

export function projected(scenario: Scenario, discount: number, spot: number) {
  if (scenario.navPerShare <= 0) return null;
  const price = scenario.navPerShare * (1 - discount / 100);
  return { price, change: (price / spot - 1) * 100 };
}
