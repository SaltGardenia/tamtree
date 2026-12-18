import { useEffect, useMemo, type Dispatch, type SetStateAction } from 'react';
import { useQuery } from '@tanstack/react-query';

import { listTriggerHealth, type TriggerHealth } from '../../lib/api/flows';
import type { CanvasNode } from '../convert';
import type { useEditorRun } from '../run/use-editor-run';
import { isSideEffecting } from '../types';

/** What the canvas hands the tile status. */
export interface TileStatusInput {
  flowId: string;
  live: ReturnType<typeof useEditorRun>['live'];
  setNodes: Dispatch<SetStateAction<CanvasNode[]>>;
}

/** Stamps what the server says about each step onto its tile: the pinned run's
 *  live progress (status, error, wait, stale stream, dry run, sent) and the
 *  registered trigger's health dot. */
export function useTileStatus({ flowId, live, setNodes }: TileStatusInput) {
  /* Live run progress → the tile's state layer, plus the failure reason and
     the run it belongs to (so the failed tile's chip can link to the trace).

     The *pinned* run's stream, not merely this session's. Pin an older run
     while your own is still going and this clears, because the tile would
     otherwise carry one run's live status over another run's border. */
  useEffect(() => {
    setNodes((current) =>
      current.map((node) => {
        const state = live?.nodes[node.id];
        const status = state?.status ?? 'idle';
        const runError = state?.error ?? undefined;
        const runId = live?.runId;
        // Only meaningful while `status === 'running'`; carried along here
        // rather than in its own effect because it always changes in lockstep
        // with `status` (both come off the same `state`).
        const startedAt = state?.startedAt;
        // A suspended step's wait, for the tile's countdown.
        const runWaiting = state?.waiting ?? null;
        // The stream carrying this run has stopped delivering. The tile
        // keeps what it knows and stops animating it — see `TamtreeNodeData`.
        const runStale = live?.connection === 'lost' || undefined;
        // Undefined rather than `false`, like `runStale`, so a step that
        // ran for real adds nothing to the node data.
        const runDryRun = state?.dryRun || undefined;
        // A side-effecting step that finished without a dry run sent.
        const runSent =
          (state?.status === 'succeeded' &&
            !state.dryRun &&
            node.data.manifest !== null &&
            node.data.manifest !== undefined &&
            isSideEffecting(node.data.manifest, node.data.instance.params)) ||
          undefined;
        if (
          node.data.runStatus === status &&
          node.data.runError === runError &&
          node.data.runId === runId &&
          node.data.startedAt === startedAt &&
          node.data.runWaiting === runWaiting &&
          node.data.runStale === runStale &&
          node.data.runDryRun === runDryRun &&
          node.data.runSent === runSent
        ) {
          return node;
        }
        return {
          ...node,
          data: {
            ...node.data,
            runStatus: status,
            runError,
            runId,
            startedAt,
            runWaiting,
            runStale,
            runDryRun,
            runSent,
          },
        };
      }),
    );
  }, [live, setNodes]);

  /* Registered-trigger health → the dot on trigger nodes. Polled
     on a 30 s interval and on window focus — fires are minutes apart at best
     (the poll-interval floor), so this needs no SSE. Empty until the flow is
     activated; a failed fetch simply leaves the dots off. */
  const triggerHealth = useQuery({
    queryKey: ['trigger-health', flowId],
    queryFn: () => listTriggerHealth(flowId),
    enabled: Boolean(flowId),
    refetchInterval: 30_000,
    refetchOnWindowFocus: true,
  });
  const healthByNode = useMemo(() => {
    const byNode = new Map<string, TriggerHealth>();
    for (const item of triggerHealth.data?.items ?? []) {
      if (item.node_id) byNode.set(item.node_id, item);
    }
    return byNode;
  }, [triggerHealth.data]);
  useEffect(() => {
    setNodes((current) =>
      current.map((node) => {
        const health = healthByNode.get(node.id);
        if (node.data.health === health) return node;
        return { ...node, data: { ...node.data, health } };
      }),
    );
  }, [healthByNode, setNodes]);
}
