/**
 * Pure, tested derived values for the MCP server listing card
 * — no JSX, mirroring `lib/agents/agent-card.ts`'s
 * style. Every string derives from a real enum value read from the schema
 * (`McpServer.status`, `McpServerRollupItem` counts) — never invented.
 */

import type { McpServer } from '../api/tools';
import type { McpServerRollupItem } from './mcp-rollup';

function plural(count: number, singular: string, pluralForm = `${singular}s`): string {
  return count === 1 ? singular : pluralForm;
}

export interface ServerCountChip {
  count: number;
  label: string;
  tone?: 'warn';
}

/** Zero-suppressed, caller-owned pluralisation — mirrors `agentCapabilityChips`.
 *  Deliberately no gated-tool ("Asks a person") chip here — the
 *   design reserves that count for the detail page's Tools section only.
 *  The tool count reads from `server.tool_count` (always present on the base
 *  record), not the rollup item — `needs_review_count` is rollup-only. */
export function serverCountChips(
  server: McpServer,
  item: McpServerRollupItem | undefined,
): ServerCountChip[] {
  const chips: ServerCountChip[] = [];
  if (server.tool_count > 0) chips.push({ count: server.tool_count, label: plural(server.tool_count, 'tool') });
  const needsReview = item?.needs_review_count ?? 0;
  if (needsReview > 0) {
    chips.push({
      count: needsReview,
      label: needsReview === 1 ? 'needs review' : 'need review',
      tone: 'warn',
    });
  }
  return chips;
}

const STALE_MS = 30 * 24 * 60 * 60 * 1000;

export function serverIsStale(server: McpServer, now = Date.now()): boolean {
  if (!server.last_sync_at) return false;
  return now - new Date(server.last_sync_at).getTime() > STALE_MS;
}

/** `server.tool_count` (not the rollup item's) — it's on the base record the
 *  servers list already returns, so this never depends on the rollup fetch
 *  landing. Computing it from the rollup instead would flash a false
 *  "never synced" reading for every server during the gap between the
 *  servers fetch resolving and the (separate) rollup fetch resolving. */
export function serverNeverSynced(server: McpServer): boolean {
  return server.last_sync_at === null || server.tool_count === 0;
}

export type ServerAttentionTone = 'neutral' | 'warn' | 'danger';

/** Border tone for the card/table (border only, never the sole
 *  signal — callers still surface the reason via a chip or badge). */
export function serverAttentionTone(server: McpServer): ServerAttentionTone {
  if (server.status === 'error') return 'danger';
  if (server.status === 'pending_review') return 'warn';
  if (serverNeverSynced(server)) return 'warn';
  return 'neutral';
}

export function serverStatusLabel(status: string): string {
  switch (status) {
    case 'healthy':
      return 'Healthy';
    case 'error':
      return 'Error';
    case 'pending_review':
      return 'Review changes';
    default:
      return status;
  }
}

export function authTypeLabel(authType: string): string {
  switch (authType) {
    case 'none':
      return 'No auth';
    case 'api_key':
      return 'API key';
    case 'bearer':
      return 'Bearer';
    case 'oauth2':
      return 'OAuth';
    default:
      return authType;
  }
}

export type ServerAttentionKind = 'review' | 'error' | 'never_synced' | 'stale';

export interface ServerAttentionResult {
  kind: ServerAttentionKind;
  tone: 'warn' | 'danger' | 'neutral';
  meta: string;
}

/**
 * One predicate per server, highest-priority match wins — mirrors
 * the design's priority table (review > error >
 * never synced > stale). A server can't land two rows in the queue.
 */
export function serverAttentionItem(
  server: McpServer,
  item: McpServerRollupItem | undefined,
): ServerAttentionResult | null {
  const needsReview = item?.needs_review_count ?? 0;
  if (needsReview > 0) {
    return {
      kind: 'review',
      tone: 'warn',
      meta: `${needsReview} ${plural(needsReview, 'tool has', 'tools have')} changed`,
    };
  }
  if (server.status === 'error') {
    return { kind: 'error', tone: 'danger', meta: server.last_error ?? 'Sync failed' };
  }
  if (serverNeverSynced(server)) {
    return { kind: 'never_synced', tone: 'warn', meta: 'Never synced' };
  }
  if (serverIsStale(server)) {
    return { kind: 'stale', tone: 'neutral', meta: 'Not synced in 30 days' };
  }
  return null;
}
