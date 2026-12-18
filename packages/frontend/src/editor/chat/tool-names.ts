/**
 * A tool call's `act` event names the tool by id. People read names, so the
 * chat swaps each known id for the tool's name before rendering, and leaves
 * anything it can't resolve (a name the model made up, a flow) as it is.
 * Only the ids the chat has seen are fetched, in one call.
 */

import { useQuery } from '@tanstack/react-query';
import { useMemo } from 'react';

import { listTools } from '../../lib/api/tools';
import type { ChatItem } from '../run/run';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
/** The tools route hydrates at most this many ids at once. */
const MAX_IDS = 200;

/** The tool ids among the chat's tool calls, sorted, so the query key is stable. */
export function toolIdsIn(items: readonly ChatItem[]): string[] {
  const ids = new Set<string>();
  for (const item of items) {
    if (item.type === 'act' && item.actType === 'tool' && UUID.test(item.target)) ids.add(item.target);
  }
  return [...ids].sort().slice(0, MAX_IDS);
}

/** Ask's own workspace tools have ids, not catalog rows: say what they do. */
const ASK_TOOLS: ReadonlyMap<string, string> = new Map([
  ['ask_workspace_overview', 'workspace overview'],
  ['ask_needs_attention', 'attention check'],
  ['ask_recent_runs', 'recent runs'],
  ['ask_run_details', 'run details'],
]);

/** `items` with each known tool id replaced by its name. */
export function withToolNames(items: ChatItem[], names: ReadonlyMap<string, string>): ChatItem[] {
  return items.map((item) => {
    if (item.type !== 'act' || item.actType !== 'tool') return item;
    const name = names.get(item.target) ?? ASK_TOOLS.get(item.target);
    return name ? { ...item, target: name } : item;
  });
}

export function useToolNames(items: ChatItem[]): ChatItem[] {
  const ids = toolIdsIn(items);
  const key = ids.join(',');
  const tools = useQuery({
    queryKey: ['tools', 'names', key],
    queryFn: () => listTools(undefined, { ids }),
    enabled: ids.length > 0,
    staleTime: 5 * 60_000,
    placeholderData: (previous) => previous,
  });
  const names = useMemo(
    () => new Map((tools.data?.items ?? []).map((tool) => [tool.id, tool.name])),
    [tools.data],
  );
  return useMemo(() => withToolNames(items, names), [items, names]);
}
