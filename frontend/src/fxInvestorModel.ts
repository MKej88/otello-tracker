/** Isolated, current-holdings FX scenarios. No full-NAV calculation. */
const valid = (value: number | null | undefined): value is number =>
  value != null && Number.isFinite(value) && value > 0;

export function fxExposurePerRate(price?: number | null, holding?: number | null, outstanding?: number | null): number | null {
  if (!valid(price) || !valid(holding) || !valid(outstanding)) return null;
  const exposure = price * holding / outstanding;
  return valid(exposure) ? exposure : null;
}

export function fxScenario(spot: number | null | undefined, exposure: number | null, pct: number) {
  if (!valid(spot) || !valid(exposure) || !Number.isFinite(pct) || pct <= -100) return null;
  const rate = spot * (1 + pct / 100);
  const delta = (rate - spot) * exposure;
  return valid(rate) && Number.isFinite(delta) ? { rate, delta } : null;
}

export function fxDistribution(input: number[], spot?: number | null) {
  const values = input.filter(valid).sort((a, b) => a - b);
  if (values.length < 2) return null;
  const low = values[0], high = values[values.length - 1];
  const quantile = (p: number) => {
    const index = (values.length - 1) * p, lower = Math.floor(index);
    return values[lower] + (values[Math.ceil(index)] - values[lower]) * (index - lower);
  };
  const position = (n: number) => high === low ? (n < low ? 0 : n > high ? 100 : 50) : Math.max(0, Math.min(100, (n-low)/(high-low)*100));
  const median = quantile(.5);
  return { low, high, median, average: values.reduce((a,b)=>a+b,0)/values.length,
    p10: quantile(.1), p90: quantile(.9),
    p10Position: position(quantile(.1)), p90Position: position(quantile(.9)), count: values.length,
    p25Position: position(quantile(.25)), p75Position: position(quantile(.75)), medianPosition: position(median),
    spotPosition: valid(spot) ? position(spot) : null,
    percentile: valid(spot) ? values.filter(n=>n<=spot).length/values.length*100 : null,
    outside: valid(spot) && (spot < low || spot > high),
  };
}


/** A historical rank describes observed prices, never fair value or future return. */
export function fxHistoricalInsight(distribution: ReturnType<typeof fxDistribution>, spot?: number | null, exposure: number | null = null) {
  if (!distribution || !valid(spot) || distribution.percentile == null) return null;
  const {low,high,median,percentile} = distribution;
  const level = low === high && spot === low ? "flat" : spot < low ? "below" : spot > high ? "above"
    : percentile <= 10 ? "veryLow" : percentile <= 25 ? "low" : percentile >= 90 ? "veryHigh" : percentile >= 75 ? "high" : "normal";
  const tone = ["below","veryLow","low"].includes(level) ? "negative" : ["above","veryHigh","high"].includes(level) ? "positive" : "neutral";
  const vsMedian = (spot/median-1)*100;
  const toMedian = (median/spot-1)*100;
  const navDelta = valid(exposure) ? (median-spot)*exposure : null;
  return {level,tone,vsMedian,toMedian,navDelta:navDelta != null && Number.isFinite(navDelta) ? navDelta : null};
}
