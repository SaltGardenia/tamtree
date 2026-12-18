import { useCallback, type Dispatch, type MutableRefObject, type SetStateAction } from 'react';
import type { Edge } from '@xyflow/react';

import { edgeId, newNodeInstance, type CanvasNode } from '../convert';
import { inheritMembership, type ReflowMembership } from '../subflow/subflow-reflow';
import type { NodeManifest } from '../types';
import { dropEdge, dropEligibility, type PortDrop } from './drop-connect';
import {
  downstreamOf,
  insertLayout,
  insertPorts,
  spliceEdges,
  type EdgeInsertTarget,
} from './edge-insert';
import { NODE_SLOT_W } from './tiles';
import type { useDraftHistory } from './use-draft-history';

/** What the canvas hands the step inserts. */
export interface StepInsertsInput extends Pick<ReturnType<typeof useDraftHistory>, 'pendingCommit'> {
  nodes: CanvasNode[];
  setNodes: Dispatch<SetStateAction<CanvasNode[]>>;
  edges: Edge[];
  setEdges: Dispatch<SetStateAction<Edge[]>>;
  /** Which nodes each open frame pushes aside; a new step joins its anchor's. */
  frameMembers: MutableRefObject<Map<string, ReflowMembership>>;
  /** Closes the picker a port drop opened. */
  setPortDropTarget: Dispatch<SetStateAction<PortDrop | null>>;
  /** Says when an inserted step has no `main` output to rewire. */
  setInsertHint: Dispatch<SetStateAction<{ nodeId: string; targetId: string; name: string } | null>>;
  /** Soft freeze: a Composer turn is running, or the canvas is read-only. */
  frozen: boolean;
}

/** Adding a step, each as one undo entry: at a point, after a step (wired
 *  main to main), from a port let go over blank canvas, or spliced into a
 *  connection. Each new step takes the selection. */
export function useStepInserts({
  nodes,
  setNodes,
  edges,
  setEdges,
  frameMembers,
  setPortDropTarget,
  setInsertHint,
  frozen,
  pendingCommit,
}: StepInsertsInput) {
  const addNode = useCallback(
    (manifest: NodeManifest, position: { x: number; y: number }) => {
      if (frozen) return; // soft freeze
      setNodes((current) => {
        const existing = new Set(current.map((node) => node.id));
        const instance = newNodeInstance(manifest, position, existing);
        return [
          // The new step takes the selection: it is the one you are about to
          // configure, and a drop that left the previous selection intact sent
          // your next inspector edit to the wrong node.
          ...current.map((node) => (node.selected ? { ...node, selected: false } : node)),
          {
            id: instance.id,
            type: 'tamtree' as const,
            position,
            selected: true,
            data: { instance, manifest, runStatus: 'idle' as const },
          },
        ];
      });
      pendingCommit.current = true;
    },
    [setNodes, frozen],
  );

  /* Add a step immediately after `anchor` and wire it up, as one undo entry.
     Only `main`→`main` is connected: those are the ports that mean "and then",
     and guessing at an If's `true`/`false` or an error output would wire the
     flow wrongly while looking like it had helped. If either side has no main
     port, the step still lands — unconnected and lint-flagged, which is the
     honest outcome and exactly what a drag-drop produces.

     The node id is minted here, before either updater runs — same shape as
     `insertIntoEdge` below, for the same reason. Minting it *inside* the
     `setNodes` updater (the previous shape) works fine standalone, but a
     nested `setEdges` call inside that updater does not: under StrictMode's
     double-invoked updaters, the second pass mints a fresh id off the same
     `existingIds` while the first pass's edge — already queued — still points
     at the id the first pass minted. Both `setEdges` calls are honoured, only
     the second `setNodes` result is kept, so the edge is left pointing at a
     node that no longer exists. One mint, two pure updaters, one commit. */
  const appendAfter = useCallback(
    (anchor: CanvasNode, manifest: NodeManifest) => {
      const position = { x: anchor.position.x + NODE_SLOT_W, y: anchor.position.y };
      const canChain =
        (anchor.data.manifest?.outputs ?? []).some((port) => port.name === 'main') &&
        manifest.inputs.some((port) => port.name === 'main');
      const instance = newNodeInstance(manifest, position, new Set(nodes.map((node) => node.id)));
      /* Laid out beside the anchor in *stored* space, so it has to be pushed
         aside by whatever pushes the anchor aside — otherwise a `+` pressed
         while a frame is open puts the new step beside where the anchor is
         kept rather than beside where it is seen, which on a wide frame means
         inside the frame. */
      inheritMembership(frameMembers.current, anchor.id, instance.id);
      setNodes((current) => [
        ...current.map((node) => (node.selected ? { ...node, selected: false } : node)),
        {
          id: instance.id,
          type: 'tamtree' as const,
          position,
          // The new step is what you want to configure next.
          selected: true,
          data: { instance, manifest, runStatus: 'idle' as const },
        },
      ]);
      if (canChain) {
        const connection = {
          from_node: anchor.id,
          from_port: 'main',
          to_node: instance.id,
          to_port: 'main',
        };
        setEdges((current) => [
          ...current,
          {
            id: edgeId(connection),
            type: 'data' as const,
            source: anchor.id,
            sourceHandle: 'out-main',
            target: instance.id,
            targetHandle: 'in-main',
          },
        ]);
      }
      pendingCommit.current = true;
    },
    [nodes, setNodes, setEdges],
  );

  /* The picked step for a port dropped on empty canvas: placed where the drag
     ended, connected from that port, one undo entry (`drop-connect.ts`). */
  const dropStep = useCallback(
    (drop: PortDrop, manifest: NodeManifest) => {
      setPortDropTarget(null);
      if (frozen) return; // soft freeze
      const instance = newNodeInstance(manifest, drop.position, new Set(nodes.map((node) => node.id)));
      inheritMembership(frameMembers.current, drop.source, instance.id);
      setNodes((current) => [
        ...current.map((node) => (node.selected ? { ...node, selected: false } : node)),
        {
          id: instance.id,
          type: 'tamtree' as const,
          position: drop.position,
          selected: true,
          data: { instance, manifest, runStatus: 'idle' as const },
        },
      ]);
      if (!dropEligibility(manifest)) {
        const edge = dropEdge(drop, instance.id);
        setEdges((current) => [
          ...current,
          {
            ...edge,
            id: edgeId({
              from_node: drop.source,
              from_port: drop.sourcePort,
              to_node: instance.id,
              to_port: 'main',
            }),
            type: 'data' as const,
          },
        ]);
      }
      pendingCommit.current = true;
    },
    [frozen, nodes, setNodes, setEdges],
  );

  /* Splice a step into an existing connection, as **one** undo entry.
     `edge-insert.ts` owns every decision; this owns the state.

     The node id is minted here, before either updater runs, and passed to
     both. `addNode` mints its id *inside* a `setNodes` updater and never gives
     it back, which is fine when nothing else needs it — but the edges cannot
     be built without it, and reading it back out of a state update is exactly
     the race that would split the splice into two history entries (or wire the
     second half to a stale id). One mint, two pure updaters, one commit.

     Both `setNodes` and `setEdges` fire in the same event handler, so React
     batches them into a single render and the effect that emits the draft sees
     the finished graph — which is what makes the coalesced `pendingCommit`
     produce exactly one snapshot. */
  const insertIntoEdge = useCallback(
    (target: EdgeInsertTarget, manifest: NodeManifest) => {
      if (frozen) return; // soft freeze
      const from = nodes.find((node) => node.id === target.source);
      const to = nodes.find((node) => node.id === target.target);
      if (!from || !to) return;
      const ports = insertPorts(manifest);
      if (!ports.in) return; // the picker disables these; belt and braces

      const { position, shift } = insertLayout(from.position, to.position);
      const instance = newNodeInstance(manifest, position, new Set(nodes.map((node) => node.id)));
      /* A tight pair has no room for a third tile, so the downstream half of
         the flow slides right. `stopAt` the source so a loop back to it moves
         nothing. */
      const moving =
        shift > 0 ? downstreamOf(target.target, edges, new Set([target.source])) : new Set<string>();

      setNodes((current) => [
        ...current.map((node) => ({
          ...node,
          ...(node.selected ? { selected: false } : {}),
          ...(moving.has(node.id)
            ? { position: { x: node.position.x + shift, y: node.position.y } }
            : {}),
        })),
        {
          id: instance.id,
          type: 'tamtree' as const,
          position,
          // The step you just inserted is the one you configure next.
          selected: true,
          data: { instance, manifest, runStatus: 'idle' as const, entering: true },
        },
      ]);
      setEdges((current) => spliceEdges(current, target, instance.id, ports));
      pendingCommit.current = true;

      /* No `main` output — an If, a Switch, an Approval. The old connection is
         gone and we refuse to guess which branch replaces it, so say so:
         a silently orphaned step is the failure mode this prompt exists to
         prevent. */
      setInsertHint(
        ports.out
          ? null
          : { nodeId: instance.id, targetId: target.target, name: manifest.display_name },
      );
    },
    [frozen, nodes, edges, setNodes, setEdges],
  );

  return { addNode, appendAfter, dropStep, insertIntoEdge };
}
