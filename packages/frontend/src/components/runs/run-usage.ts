/**
 * What a run cost, from whichever of the two sources is currently true.
 *
 * The run row's rollup is server truth, and it is **only written in the
 * terminal transition** — so a run that is still going reports zeros on its own
 * record while its steps are already spending money. Summing the steps we have
 * is the honest answer until the authoritative total lands, and switching to
 * that total when it does is what stops a finished run's cost drifting from
 * `/runs`.
 *
 * Lifted out of `RunDetailPage` unchanged rather than reimplemented in the
 * editor's drawer. It is the one piece of real arithmetic on that page, and a
 * second copy is exactly where the two surfaces would first disagree about a
 * live run — the run-detail gap analysis named this extraction as the work item
 * behind half its list.
 */

import type { StepOut, StudioRun } from '../../lib/api/flows';
import {
  formatRunCost,
  formatUsd,
  runCostNote,
  weakestCostSource,
  type CostSource,
  type RunCostBasis,
} from '../../lib/ui/format';

/** A run that has stopped moving. `awaiting_human` is not here on purpose: a
 *  parked run is still going, and its steps are still the better sum. */
export const TERMINAL_RUN = new Set(['succeeded', 'failed', 'cancelled']);

export interface RunUsage {
  tokens: number;
  cost: number;
  /**
   * The weakest rung that priced any of `cost` — what the figure is
   * worth. `null` from the run row's own rollup, which stores a total and not
   * the sources behind it; a summed one knows.
   */
  source: CostSource;
  /**
   * How many of the run's steps spent tokens that nothing could price. Their
   * money is in no total, here or anywhere — the count is the only place it
   * shows. `0` from the run row's rollup for the same reason `source` is null.
   */
  unpricedSteps: number;
  /** Steps that reported usage at all — `0` means nothing metered ran. */
  meteredSteps: number;
  /** Steps that replayed pinned data and never ran. */
  pinnedSteps: number;
  /** Of those, the ones that reused a past run's output. */
  reusedSteps: number;
}

export function runUsage(
  run: Pick<StudioRun, 'tokens_in' | 'tokens_out' | 'total_cost_usd' | 'status'>,
  steps: readonly StepOut[],
): RunUsage {
  /* The counts come from the steps whichever total is shown: the run row stores
     a sum, not what is behind it, and a finished run whose narration went
     unpriced must still say so beside its $2.88. */
  const basis = {
    unpricedSteps: steps.filter((step) => step.cost_source === 'unpriced').length,
    meteredSteps: steps.filter((step) => step.cost_source != null).length,
    pinnedSteps: steps.filter((step) => step.origin === 'pinned').length,
    reusedSteps: steps.filter((step) => step.origin === 'pinned' && step.source === 'recorded').length,
  };
  if (TERMINAL_RUN.has(run.status) && (run.tokens_in || run.tokens_out || run.total_cost_usd)) {
    return {
      tokens: run.tokens_in + run.tokens_out,
      cost: run.total_cost_usd,
      source: null,
      ...basis,
    };
  }
  return {
    tokens: steps.reduce((sum, step) => sum + step.tokens_in + step.tokens_out, 0),
    // `?? 0` is safe *because* `source` and `unpricedSteps` carry what the
    // null meant. Dropping an unpriced step from the sum without saying so is
    // the whole bug; saying so is what makes the sum publishable.
    cost: steps.reduce((sum, step) => sum + (step.cost_usd ?? 0), 0),
    source: weakestCostSource(steps.map((step) => step.cost_source)),
    ...basis,
  };
}

/**
 * What a list payload says about a total: a run's own row, or a chat's turns
 * summed. Both carry the same three counts beside the figure.
 */
export interface CostCounts {
  total_cost_usd: number;
  tokens_in: number;
  tokens_out: number;
  metered_steps?: number;
  pinned_steps?: number;
  unpriced_steps?: number;
}

/** The counts behind a total, or `null` from a server that predates them. */
export function costBasisOf(row: CostCounts): RunCostBasis | null {
  if (row.metered_steps === undefined) return null;
  return {
    meteredSteps: row.metered_steps,
    pinnedSteps: row.pinned_steps ?? 0,
    unpricedSteps: row.unpriced_steps ?? 0,
    tokens: row.tokens_in + row.tokens_out,
  };
}

/**
 * A total worded by `formatRunCost`, so a pinned replay or a chat that metered
 * nothing never reads `free`, and an unpriced call reads `—` or a floor. The
 * bare `formatUsd` only where the server sent no counts to word it by.
 */
export function costLabel(row: CostCounts): string {
  const basis = costBasisOf(row);
  return basis ? formatRunCost(row.total_cost_usd, basis) : formatUsd(row.total_cost_usd);
}

/** The reason beside `costLabel`, for a `title`; `undefined` for a plain total
 *  or a server that sent no counts. */
export function costNote(row: CostCounts): string | undefined {
  const basis = costBasisOf(row);
  return basis ? runCostNote(basis) : undefined;
}
