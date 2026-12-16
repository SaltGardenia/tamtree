/**
 * Client mirror of `GET /api/agents/rollup`: one batched
 * query set for the whole agents listing. Field names match the server's
 * JSON, which is the contract (`lib/api/agents.ts`'s style).
 */

import { api } from '../api/api';

export interface AgentRollupEntry {
  agent_id: string;
  /** Active-graph scan, runs-independent. */
  referenced_by_flows: number;
  runs: number;
  /** `window_days` buckets, UTC, oldest -> newest, zero-filled. */
  runs_by_day: number[];
  last_run_at: string | null;
  /**
   * Whole-run spend for every run referencing this agent — the same money
   * appears against every agent in a multi-agent flow, so this must never be
   * summed across entries. `Decimal` on the server, so a JSON string — never
   * coerce and re-round.
   */
  spend_usd: string;
  /** The part of `spend_usd` tied to this agent by ledger key. Summable. */
  own_spend_usd: string;
  /**
   * Runs that spent money none of which could be attributed. A low
   * `own_spend_usd` beside a non-zero count here means "not measured".
   */
  unattributed_runs: number;
}

export interface AgentRollupTotals {
  agents_total: number;
  added_this_month: number;
  runs: number;
  runs_prev: number;
  avg_run_ms: number | null;
  spend_usd: string;
  spend_prev: string;
  distinct_flows: number;
}

export interface AgentRollup {
  window_days: number;
  totals: AgentRollupTotals;
  agents: AgentRollupEntry[];
}

export const getAgentsRollup = (days = 7) => api<AgentRollup>(`/api/agents/rollup?days=${days}`);
