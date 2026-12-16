/**
 * The tools adapter for `PickerDialog` — the one that has to survive
 * a real workspace. Search and group expansion both go to the server
 * (`q` / `mcp_server_id` / `limit`), so the browser never holds the catalog.
 *
 * Only approved tools are offered: `attach_checks` would reject anything else,
 * and offering a row that the save will refuse is worse than not offering it.
 * Suspended/pending tools stay visible where they matter — on the rows
 * of an agent that already has them, via the summaries.
 */

import type { StatusTone } from '../ui';
import type { PickerAdapter, PickerGroup, PickerResult } from './PickerDialog';
import { toolBadge, toolSource } from './attachment-items';
import { listMcpServers, listTools, type Tool } from '../../lib/api/tools';

/** One page of picker results; 50 keeps the dialog scannable. */
export const TOOL_PICKER_LIMIT = 50;

/** Every `mcp_server_status` value gets a dot — "connected" is a status too,
 *  not just the absence of one. */
const SERVER_STATUS: Record<string, { label: string; tone: StatusTone }> = {
  healthy: { label: 'Connected', tone: 'good' },
  error: { label: 'Not connecting', tone: 'danger' },
  pending_review: { label: 'Review changes', tone: 'warn' },
};

/** Connected servers first, so a long list doesn't bury the ones that work
 *  under the broken ones; alphabetical within a tier for stability. */
const STATUS_RANK: Record<string, number> = { healthy: 0, pending_review: 1, error: 2 };

/**
 * The group holding tools with no MCP server behind them — built-ins, workflows,
 * community. `none` is the server's own sentinel for that filter, so the group
 * id doubles as the query it runs.
 */
export const BUILT_IN_GROUP_ID = 'none';

function toOption(tool: Tool) {
  return {
    id: tool.id,
    name: tool.name,
    detail: [tool.description, toolSource(tool)].filter(Boolean).join(' · ') || undefined,
    badge: toolBadge(tool),
    // Lets the group header's select-all/"N of M added" work for
    // this option regardless of whether it was found via search, browse, or
    // an expanded group.
    groupId: tool.mcp_server_id ?? BUILT_IN_GROUP_ID,
    // Same pairing `toolItem` makes: the id groups, the name titles. Without it
    // a freshly picked tool has no group name to render under.
    groupLabel: tool.mcp_server_name ?? 'Built-in',
  };
}

function toResult(page: { items: Tool[]; total: number }): PickerResult {
  return { options: page.items.map(toOption), total: page.total };
}

const countLabel = (count: number) => `${count} ${count === 1 ? 'tool' : 'tools'}`;

/**
 * `attachedServerIds`: the `mcp_server_id` of every tool already
 * attached to the agent — `null` for a Built-in one — so each group's header
 * can show "N of M added" from data the caller already has (the loaded
 * agent's own tool summaries), never a new fetch just to count.
 */
export function toolPickerAdapter(attachedServerIds: Array<string | null> = []): PickerAdapter {
  const attachedCounts = new Map<string, number>();
  for (const serverId of attachedServerIds) {
    const key = serverId ?? BUILT_IN_GROUP_ID;
    attachedCounts.set(key, (attachedCounts.get(key) ?? 0) + 1);
  }

  return {
    noun: 'tool',
    search: (query) => ({
      queryKey: ['tools', 'picker', 'search', query],
      queryFn: () =>
        listTools('approved', { q: query, limit: TOOL_PICKER_LIMIT }).then(toResult),
    }),
    groups: () => ({
      queryKey: ['tools', 'picker', 'groups'],
      queryFn: async () => {
        // Two requests regardless of how many servers exist: the server list
        // (which already carries `tool_count`) and a 1-row probe that reports,
        // via `total`, how many tools have no server behind them.
        const [servers, builtIn] = await Promise.all([
          listMcpServers(),
          listTools('approved', { mcpServerId: BUILT_IN_GROUP_ID, limit: 1 }),
        ]);
        const sorted = [...servers.items].sort((a, b) => {
          const rank = (STATUS_RANK[a.status] ?? 3) - (STATUS_RANK[b.status] ?? 3);
          return rank !== 0 ? rank : a.name.localeCompare(b.name);
        });
        const groups: PickerGroup[] = sorted.map((server) => ({
          id: server.id,
          label: server.name,
          // Approved-only picker: a `pending_review` server has at least one
          // drifted tool the approved-only fetch will silently omit, so the
          // plain tool count can read higher than what actually shows up
          // once expanded — say why instead of just the raw total.
          detail:
            server.status === 'pending_review' ? 'Some tools pending approval' : countLabel(server.tool_count),
          status: SERVER_STATUS[server.status],
          statusHref: server.status === 'pending_review' ? `/tools/servers/${server.id}` : undefined,
          total: server.tool_count,
          attachedCount: attachedCounts.get(server.id) ?? 0,
        }));
        if (builtIn.total > 0) {
          groups.push({
            id: BUILT_IN_GROUP_ID,
            label: 'Built-in',
            detail: countLabel(builtIn.total),
            total: builtIn.total,
            attachedCount: attachedCounts.get(BUILT_IN_GROUP_ID) ?? 0,
          });
        }
        return groups;
      },
    }),
    groupContents: (groupId) => ({
      queryKey: ['tools', 'picker', 'group', groupId],
      queryFn: () =>
        listTools('approved', { mcpServerId: groupId, limit: TOOL_PICKER_LIMIT }).then(toResult),
    }),
  };
}
