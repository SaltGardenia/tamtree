/**
 * Client mirror of `GET /api/mcp-servers/rollup`: one
 * batched query set for the whole tools listing. Field names match the
 * server's JSON, mirroring `lib/agents/agent-rollup.ts`'s style.
 */

import { api } from '../api/api';

export interface McpServerRollupItem {
  server_id: string;
  tool_count: number;
  needs_review_count: number;
  side_effecting_count: number;
  agents_using: number;
  calls: number;
  /** `window_days` buckets, UTC, oldest -> newest, zero-filled. */
  calls_by_day: number[];
  last_call_at: string | null;
}

export interface McpServerRollupTotals {
  servers_total: number;
  servers_healthy: number;
  /** error | pending_review | never synced | stale 30d+ */
  servers_attention: number;
  /** MCP-sourced tools only. */
  tools_total: number;
  needs_review_total: number;
  calls: number;
}

export interface McpServerRollup {
  window_days: number;
  totals: McpServerRollupTotals;
  items: McpServerRollupItem[];
}

export const getMcpServersRollup = (days = 7) =>
  api<McpServerRollup>(`/api/mcp-servers/rollup?days=${days}`);
