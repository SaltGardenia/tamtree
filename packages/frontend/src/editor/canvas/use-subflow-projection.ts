import { useMemo, type MutableRefObject } from 'react';
import type { Edge } from '@xyflow/react';

import type { CanvasNode } from '../convert';
import { frameOriginFor, projectSubflow, type FrameOrigin } from '../subflow/subflow-projection';
import {
  frameMembership,
  reflowOffsets as computeReflowOffsets,
  type Point as ReflowPoint,
  type ReflowMembership,
} from '../subflow/subflow-reflow';
import type { NodeManifest } from '../types';
import type { DocRegistry } from './canvas-docs';
import type { DisplayNode, SubflowFrame } from './display-graph';
import { TILE_SIZE } from './tiles';
import type { useChildDocs } from './use-child-docs';

type ChildDocs = ReturnType<typeof useChildDocs>;

/** What the canvas hands the sub-flow projection. The refs are the canvas's
 *  own, declared above every hook that reads them; this hook writes them. */
export interface SubflowProjectionInput {
  nodes: CanvasNode[];
  manifests: Map<string, NodeManifest>;
  docRegistry: DocRegistry;
  expandedChildren: ChildDocs['expandedChildren'];
  childFlows: ChildDocs['childFlows'];
  childDraft: ChildDocs['childDraft'];
  ancestors: ChildDocs['ancestors'];
  /** Frames that are shutting, reported at a tile's size. */
  collapsing: ReadonlySet<string>;
  frameOrigins: MutableRefObject<Map<string, { childId: string; origin: FrameOrigin }>>;
  frameMembers: MutableRefObject<Map<string, ReflowMembership>>;
  reflowOffsets: MutableRefObject<ReadonlyMap<string, ReflowPoint>>;
  subflowNodesRef: MutableRefObject<CanvasNode[]>;
}

/** The open frames' child flows projected onto the canvas (their nodes, edges
 *  and each frame's header facts), and the display-only shift each parent node
 *  carries so an open frame has room. */
export function useSubflowProjection({
  nodes,
  manifests,
  docRegistry,
  expandedChildren,
  childFlows,
  childDraft,
  ancestors,
  collapsing,
  frameOrigins,
  frameMembers,
  reflowOffsets,
  subflowNodesRef,
}: SubflowProjectionInput) {
  /* The projection, and what each frame's header should say. Refusals are kept
     rather than dropped: a step that cannot expand has to say why, or the
     affordance just looks broken. */
  const subflowGraph = useMemo(() => {
    const frames = new Map<string, SubflowFrame>();
    const projected: DisplayNode[] = [];
    const projectedEdges: Edge[] = [];

    expandedChildren.forEach((entry, index) => {
      const child = childFlows[index];
      if (!child) return; // still loading, or a child that is gone
      /* The registry's draft, not the fetched one: edits made inside this frame
         live in the registry, and projecting the server's copy would paint them
         away on the next render. */
      const draft = childDraft(entry.childId, child.definition);
      if (!draft) return;
      /* Set-if-absent, and idempotent: computing the same minimum twice gives
         the same answer, so a StrictMode double render is harmless. */
      const held = frameOrigins.current.get(entry.stepId);
      const origin =
        held && held.childId === entry.childId
          ? held.origin
          : frameOriginFor(draft);
      frameOrigins.current.set(entry.stepId, { childId: entry.childId, origin });

      const projection = projectSubflow({
        stepId: entry.stepId,
        childFlowId: entry.childId,
        child: draft,
        manifests,
        ancestors,
        origin,
      });
      if (projection.kind === 'refused') {
        frames.set(entry.stepId, projection);
        return;
      }
      frames.set(entry.stepId, {
        kind: 'expanded',
        width: projection.width,
        height: projection.height,
        childFlowId: entry.childId,
        childName: child.name,
        steps: draft.nodes?.length ?? 0,
        /* The preview is the child's draft; a run would use its published
           version. Worth saying out loud on the frame. */
        unpublishedChanges: child.published_version === 0,
        /* Edited here and not yet sent to the server. Distinct from
           `unpublishedChanges`, which is about the *server's* draft being ahead
           of its published version — this one is about the browser being ahead
           of the server. */
        dirty: docRegistry.get(entry.childId)?.dirty ?? false,
        lockedBy: docRegistry.get(entry.childId)?.lockedBy ?? null,
      });
      projected.push(...(projection.nodes as DisplayNode[]));
      projectedEdges.push(...projection.edges);
    });

    subflowNodesRef.current = projected as CanvasNode[];
    return { frames, nodes: projected, edges: projectedEdges };
  }, [expandedChildren, childFlows, childDraft, docRegistry, manifests, ancestors]);

  /**
   * The display-only shift each of the parent's nodes carries so that an open
   * frame has room to be open (`subflow-reflow.ts`).
   *
   * Membership is captured here, set-if-absent, exactly as `subflowGraph`
   * captures each frame's origin and for the same reason — this is the render on
   * which the frame first exists, so `nodes` still holds the layout as it was
   * before anything made way. Entries for frames that have closed are pruned in
   * the same pass, which is what makes re-expanding measure afresh.
   *
   * Depends on `nodes`, so it re-runs on every frame of a drag. That is the
   * point: the *amount* is read off the frame's live size, so adding a step
   * inside a child widens the frame and its neighbours move in the same frame.
   * Only the membership is frozen.
   */
  const nodeOffsets = useMemo(() => {
    const members = frameMembers.current;
    for (const stepId of members.keys()) {
      if (subflowGraph.frames.get(stepId)?.kind !== 'expanded') members.delete(stepId);
    }
    const extents = new Map<string, { width: number; height: number }>();
    for (const [stepId, frame] of subflowGraph.frames) {
      if (frame.kind !== 'expanded') continue;
      /* A frame that is shutting is already reported at a tile's size, so the
         neighbours start travelling back on the same tick its box starts
         shrinking. Waiting for the unmount is what made the two halves of a
         collapse happen at different times. */
      extents.set(
        stepId,
        collapsing.has(stepId) ? { width: TILE_SIZE, height: TILE_SIZE } : frame,
      );
      if (!members.has(stepId)) members.set(stepId, frameMembership(stepId, nodes));
    }
    const offsets = computeReflowOffsets(extents, members);
    /* Republished for `handleNodesChange`, which inverts it and cannot depend on
       it — see the ref's own comment. */
    reflowOffsets.current = offsets;
    return offsets;
  }, [subflowGraph, nodes, collapsing]);

  return { subflowGraph, nodeOffsets };
}
