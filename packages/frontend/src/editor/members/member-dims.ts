/**
 * member-dims — the measured-dimension side-channel for synthetic crew-member
 * nodes (the visibility fix).
 *
 * Synthetic member nodes are merged into the React Flow display graph only, never
 * into the `useNodesState` store. React Flow v12 hides a node until it has
 * dimensions (`nodeHasDimensions`), and it only *preserves* an internal node's
 * measured dimensions across renders when the incoming node object is the SAME
 * reference (`adoptUserNodes` checkEquality branch). Our member nodes are
 * re-projected as fresh objects every render with no `measured`, so React Flow
 * would lose their dimensions every render and leave them `visibility:hidden`
 * forever — the confirmed 2026-07-19 defect.
 *
 * The ResizeObserver still fires for these nodes (they're in the prop / node
 * lookup), emitting a `dimensions` NodeChange through `onNodesChange`. We divert
 * those into a small side map and re-attach them as `measured` on the projected
 * nodes, so React Flow sees known dimensions and renders them.
 *
 * Selection travels the same way, and for the same reason. A member node's
 * `selected` flag is stamped by the canvas from its own `selectedId` state, and
 * `selectedId` used to be set only by `onSelectionChange` — which React Flow
 * fires from its store, which for a controlled graph only learns about selection
 * from the flag we stamp. That circle meant a member node could never become
 * selected: clicking it emitted a `select` change that was dropped, so the flag
 * stayed false, so nothing ever fired (confirmed in a real browser, 2026-07-20 —
 * jsdom cannot click a React Flow node). Diverting the `select` change
 * breaks the circle. Position changes are still dropped: members have no stored
 * layout (their positions are derived from the lead's).
 *
 * Pure and React-free so the partition/merge logic is unit-tested without
 * mounting React Flow (which jsdom can't measure anyway).
 *
 * The partition outgrew the file's name when sub-workflow children became
 * editable — see `partitionCanvasChanges`. The module keeps the name because
 * the dimension side-channel above is still exactly what it says it is.
 */

import type { Dimensions, Node, NodeChange } from '@xyflow/react';

import { isProjectedId, isSyntheticMemberId } from '../projection-ids';
import { parseSubflowNodeId } from '../subflow/subflow-projection';

/** Measured dimensions of synthetic member nodes, keyed by their synthetic id. */
export type MemberDims = Record<string, Dimensions>;

/** A member node being selected or deselected by React Flow. */
export interface MemberSelection {
  id: string;
  selected: boolean;
}

/** A member node being dragged, or having just been dropped. `dragging`
 *  is React Flow's own flag: true for every frame of the gesture, false on the
 *  one that ends it — which is the frame the arrangement is worth storing. */
export interface MemberMove {
  id: string;
  position: { x: number; y: number };
  dragging: boolean;
}

/**
 * Split raw React Flow node changes into the ones that belong to real (persisted)
 * nodes and the parts of a synthetic member node's state the canvas owns itself.
 * `realChanges` is forwarded to `useNodesState`'s `onNodesChange`; `memberDims`
 * is merged into the side map (see `mergeMemberDims`) and fed back as `measured`;
 * `projectedSelection` drives the canvas's `selectedId` and `selectedIds`.
 *
 * **Every** selection change in the batch is returned, in order. This used to
 * keep only the last, on the reasoning that React Flow emits one per node when a
 * click moves the selection (`select:false` on the old, `select:true` on the
 * new) and the newly clicked node is what the user meant. That is true of a crew
 * member, which is single-select — and wrong of a sub-workflow's steps, which
 * are not. Dropping the `select:false` half of the batch left the old node in
 * `selectedIds`, and because a projected node's `selected` flag is *stamped from
 * `selectedIds`* the canvas then re-reported it as selected on the next render.
 * The selection could be added to and never taken from, so clicking through a
 * child's steps piled them all up and clicking the empty pane cleared none of
 * them. The caller folds the whole batch instead.
 */
/**
 * Sub-workflow children travel this channel too: they are projected the
 * same way and hit the same visibility trap. What changes with editable frames is
 * what happens to the *rest* of their changes.
 *
 * Everything that was not a dimension or a selection used to be dropped on the
 * floor here, because a projected node had no document to write to. A child's
 * steps are now editable in place, so a `sub:` change is **routed** rather than
 * swallowed: it comes back out under `subflowChanges`, keyed by the step whose
 * frame it happened in and stripped back to the child's own node id, ready to
 * apply against that child's own node array.
 *
 * `member:` ids gained the third bucket. A member is draggable now, and
 * its position is still not in any document — the editor keeps it, per user per
 * flow (`crew-layout.ts`) — so its position changes are routed out here as
 * `memberMoves` rather than dropped on the floor. `delegate:` ids keep today's
 * behaviour exactly: an edge emits no node changes, and the crew projection is
 * otherwise untouched by any of this.
 *
 * The name changed with the job. It has not been member-specific since the
 * sub-workflow projection landed, and a second projection routing through
 * something called `partitionMemberChanges` is how the next person misses it.
 */
export function partitionCanvasChanges<NodeType extends Node>(
  changes: NodeChange<NodeType>[],
): {
  realChanges: NodeChange<NodeType>[];
  memberDims: MemberDims;
  /** Every select/deselect on a projected node in this batch, in the order
   *  React Flow emitted them. Folded — not replaced — into the canvas's
   *  selection, which is the only way a deselect can survive the trip. */
  projectedSelection: MemberSelection[];
  /** Member drags, in the order React Flow reported them. A list rather
   *  than one entry: a marquee can move several members in a single batch. */
  memberMoves: MemberMove[];
  /** Changes bound for an open child's own document, keyed by the parent step
   *  whose frame they happened in, de-prefixed to the child's node ids. */
  subflowChanges: Map<string, NodeChange<NodeType>[]>;
} {
  const realChanges: NodeChange<NodeType>[] = [];
  const memberDims: MemberDims = {};
  const projectedSelection: MemberSelection[] = [];
  const memberMoves: MemberMove[] = [];
  const subflowChanges = new Map<string, NodeChange<NodeType>[]>();
  for (const change of changes) {
    const id = 'id' in change ? change.id : undefined;
    if (id && isProjectedId(id)) {
      if (change.type === 'dimensions' && change.dimensions) {
        memberDims[id] = change.dimensions;
      } else if (change.type === 'select') {
        projectedSelection.push({ id, selected: change.selected });
      } else if (change.type === 'position' && change.position && isSyntheticMemberId(id)) {
        /* Only a real member: a `sub:` child's position belongs to its own
           document and is routed below, and the ghost is not draggable at all
           (`crewMemberGraph`), so nothing here can be one. */
        memberMoves.push({ id, position: change.position, dragging: Boolean(change.dragging) });
      }
      /* Dimensions and selection are *also* routed on, not instead: the side
         map keeps the node visible and the canvas owns the selection, while the
         child's document needs the same select to keep its own node flags in
         step. Only a `sub:` id has a document to route to. */
      const projected = parseSubflowNodeId(id);
      if (projected) {
        const forStep = subflowChanges.get(projected.stepId) ?? [];
        forStep.push({ ...change, id: projected.childNodeId } as NodeChange<NodeType>);
        subflowChanges.set(projected.stepId, forStep);
      }
      continue;
    }
    realChanges.push(change);
  }
  return { realChanges, memberDims, projectedSelection, memberMoves, subflowChanges };
}

/**
 * Merge freshly measured member dimensions into the running map, returning the
 * SAME reference when nothing changed. Referential stability matters: this map
 * feeds `measured` back onto the nodes, and a needless new object would re-render
 * the canvas (and, since React Flow keeps observing these nodes, risk a measure
 * feedback loop). Ids no longer present are left untouched — they cost nothing
 * and a member's id is stable while its index holds; stale entries are harmless.
 */
export function mergeMemberDims(prev: MemberDims, incoming: MemberDims): MemberDims {
  let changed = false;
  const next: MemberDims = { ...prev };
  for (const [id, dim] of Object.entries(incoming)) {
    const existing = prev[id];
    if (!existing || existing.width !== dim.width || existing.height !== dim.height) {
      next[id] = dim;
      changed = true;
    }
  }
  return changed ? next : prev;
}
