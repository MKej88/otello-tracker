export function allocate(cash: number, shares: number, nav: number, price: number,
                         reserve: number, budget: number, dividend: number) {
  if (![cash, shares, nav, price, reserve, budget, dividend].every(Number.isFinite)
      || shares < 1 || price <= 0 || nav <= 0 || Math.min(reserve, budget, dividend) < 0
      || reserve + budget + dividend > cash + 1e-9) return null;
  const bought = Math.min(shares - 1, Math.floor(budget * 1e6 / price));
  const spent = bought * price / 1e6;
  const remaining = shares - bought;
  return {
    bought, remaining, spent, balance: cash - spent - dividend,
    payout: dividend * 1e6 / remaining,
    navAfter: (nav * shares - (spent + dividend) * 1e6) / remaining,
  };
}

export function netDividend(result: number, share: number, tax: number, fx: number, payout: number) {
  if (![result, share, tax, fx, payout].every(Number.isFinite) || result < 0 || fx <= 0
      || [share, tax, payout].some(value => value < 0 || value > 100)) return null;
  return result * (share / 100) * (1 - tax / 100) * fx * (payout / 100);
}
