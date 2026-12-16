/**
 * Budgets & usage API mirrors: `/api/budgets` CRUD and
 * `/api/usage/summary` month-to-date rollup. Field names match the server's
 * Pydantic models — the JSON is the contract.
 */

import { api } from './api';

export interface Budget {
  monthly_limit_usd: string;
  enabled: boolean;
  /**
   * Percent of the cap at which the page warns, 1–100. A cap that only ever
   * hard-stops is a bad product — this is the tier before the cut-off.
   */
  warn_threshold_pct: number;
  /**
   * How many unpriced calls in the month the workspace tolerates before new
   * runs are refused with `unpriced_spend_blocked`. `0` is off, and is the
   * default: spend that cannot be measured cannot be capped, but blocking on
   * it retroactively would stop runs for a condition that was fine yesterday.
   */
  unpriced_block_count: number;
  created_at: string;
  updated_at: string;
}

export interface BudgetEnvelope {
  budget: Budget | null;
}

export interface UsageSummary {
  month: string;
  tokens_in: number;
  tokens_out: number;
  /** `cost_exact + cost_estimated`; a `Decimal` on the server, so a string. */
  cost_usd: string;
  /**
   * The band behind `cost_usd`. `cost_exact` is what the provider (or this
   * workspace's own price list) says; `cost_estimated` is a public rate card;
   * `unpriced_calls` is spend that no rung could price and that is therefore in
   * neither figure. A total presented alone hides that last one.
   */
  cost_exact: string;
  cost_estimated: string;
  unpriced_calls: number;
  budget: Budget | null;
}

export interface BudgetPut {
  monthly_limit_usd: string;
  enabled?: boolean;
  /** Omitted means "leave as it is", not "reset to the default". */
  warn_threshold_pct?: number;
  /** Omitted means "leave as it is", not "reset to the default". */
  unpriced_block_count?: number;
}

export const getBudget = () => api<BudgetEnvelope>('/api/budgets');

export const putBudget = (body: BudgetPut) =>
  api<BudgetEnvelope>('/api/budgets', { method: 'PUT', body });

export const deleteBudget = () => api<void>('/api/budgets', { method: 'DELETE' });

export const getUsageSummary = () => api<UsageSummary>('/api/usage/summary');
