/**
 * Hydrate a *known set* of tool ids into full tools — the read side's
 * `?ids=` bulk-get.
 *
 * The surfaces that show a member's attached tools used to reach for the whole
 * workspace catalog (`['tools']`) and filter it in the browser. That is O(every
 * tool in the workspace) to render O(what this member attached): at 40 MCP
 * servers of 15 tools it fetched 618 rows to name three, and the crew member
 * inspector then rendered all 618 as checkboxes. This asks the server for the
 * ids it actually needs instead.
 *
 * `status: 'all'` on purpose: a tool that was suspended *after* it was attached
 * still has to appear on the row, badged, or the member would silently look like
 * it had one fewer capability than it does. The picker is the surface that
 * offers only approved tools — this one reports what is already bound.
 */

import { useQuery } from '@tanstack/react-query';

import { listTools, type Tool } from '../../lib/api/tools';

/** Empty ids resolve without a request; the key is order-insensitive so
 *  reordering an attachment list is a cache hit, not a refetch. */
export function attachedToolsQueryKey(ids: readonly string[]) {
  return ['tools', 'by-ids', [...ids].sort().join(',')] as const;
}

export function useAttachedTools(ids: readonly string[]): {
  tools: Tool[];
  /**
   * True once an id's *absence* from `tools` means something — that it really is
   * gone, rather than merely not fetched yet, or lost to a failed request.
   *
   * Callers must check it before saying "unavailable" or flagging a dangling
   * reference. The old whole-catalog code had the same hazard and handled it by
   * passing `null` for an unloaded catalog; this is that distinction, kept.
   */
  resolved: boolean;
} {
  const query = useQuery({
    queryKey: attachedToolsQueryKey(ids),
    queryFn: () => listTools('all', { ids: [...ids] }),
    enabled: ids.length > 0,
  });
  return {
    tools: query.data?.items ?? [],
    resolved: ids.length === 0 || query.isSuccess,
  };
}
