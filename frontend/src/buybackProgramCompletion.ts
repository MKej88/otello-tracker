export type BuybackProgramCompletion = {
  status?: string | null;
  max_shares?: number | null;
  cumulative_shares?: number | null;
  remaining_shares?: number | null;
  completion_date?: string | null;
};

// The API marks an exhausted program COMPLETED. Require the same verified
// quantity basis as the buyback page; a missing or new program is not completed.
export function isCompletedBuybackProgram(program?: BuybackProgramCompletion | null): boolean {
  const maximum = program?.max_shares;
  return program?.status === "COMPLETED"
    && typeof maximum === "number" && Number.isSafeInteger(maximum) && maximum > 0
    && program.cumulative_shares === maximum && program.remaining_shares === 0;
}
