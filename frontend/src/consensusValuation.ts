export function navAtTarget(price: number | null | undefined, target: number | null | undefined, currentContribution: number | null | undefined) {
  if (typeof price !== "number" || !Number.isFinite(price) || price <= 0 ||
      typeof target !== "number" || !Number.isFinite(target) || target <= 0 ||
      typeof currentContribution !== "number" || !Number.isFinite(currentContribution) || currentContribution <= 0) return null;
  const contribution = currentContribution * target / price;
  return { contribution, delta: contribution - currentContribution };
}

export function annualGrowth(previous: number | null | undefined, current: number | null | undefined) {
  if (typeof previous !== "number" || !Number.isFinite(previous) || previous <= 0 ||
      typeof current !== "number" || !Number.isFinite(current)) return null;
  return (current / previous - 1) * 100;
}
