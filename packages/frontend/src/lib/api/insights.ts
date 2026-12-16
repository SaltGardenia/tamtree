/**
 * Insights client: the spend/quality/activity rollup the DashboardPage
 * renders. One read of `GET /api/insights/summary?days=…` — totals for the
 * stat tiles, per-day series for the charts, top flows and quality rollups.
 */

import { api } from './api';

export interface InsightsTotals {
  runs: number;
  succeeded: number;
  failed: number;
  cancelled: number;
  active_flows: number;
  /** `cost_exact + cost_estimated`. */
  cost_usd: number;
  /**
   * The band behind `cost_usd`. `cost_exact` is what the provider (or this
   * workspace's own price list) says; `cost_estimated` is a public rate card;
   * `unpriced_calls` is spend that no rung could price and that is therefore in
   * neither figure. A total presented alone hides that last one.
   */
  cost_exact: number;
  cost_estimated: number;
  unpriced_calls: number;
  tokens_in: number;
  tokens_out: number;
}

export interface DailyPoint {
  date: string;
  runs: number;
  failed: number;
  cost_usd: number;
  avg_duration_ms: number | null;
}

export interface TopFlow {
  flow_id: string;
  name: string;
  runs: number;
  failed: number;
  cost_usd: number;
  avg_duration_ms: number | null;
}

export interface QualityRow {
  flow_id: string;
  name: string;
  flow_version: number;
  day: string;
  avg_score: number;
  sample_count: number;
  drift_alert: boolean;
}

export interface InsightsSummary {
  range_days: number;
  totals: InsightsTotals;
  daily: DailyPoint[];
  top_flows: TopFlow[];
  quality: QualityRow[];
}

export const getInsightsSummary = (days: number) =>
  api<InsightsSummary>(`/api/insights/summary?days=${days}`);
