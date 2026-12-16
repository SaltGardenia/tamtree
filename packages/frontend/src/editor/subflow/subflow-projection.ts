/**
 * subflow-projection — a child flow's real steps, drawn inside its parent's
 * canvas (workflow-v3 phase 2).
 *
 * The second projection in this editor, after `members-projection.ts`, and it
 * follows the same law: **projected nodes exist in the React Flow display
 * graph only and never in `definition.nodes`**. `graphToFlow` strips
 * them by id prefix regardless of how the canvas wires the merge, and a test
 * pins it.
 *
 * Pure and React-free, and it takes the child's definition as an
 * *argument* rather than fetching it — exactly as `crewMemberGraph` takes the
 * lead's nodes. The canvas owns the `useQuery`; this owns the geometry.
 *
 * ## The group node is the real step
 *
 * The frame is not a synthetic node wrapping the step: it *is* the step's own
 * node, re-typed and given a size. That single decision answers three React
 * Flow problems at once:
 *
 * - **Edges need no rewriting.** The node keeps its id and its manifest
 *   handles, so every connection into and out of the step still lands where it
 *   did — the frame simply becomes the shape those handles sit on.
 * - **The frame can be dragged.** `handleNodesChange` deliberately drops
 *   position changes for synthetic ids (they have no stored layout), so a
 *   synthetic frame would be nailed to the canvas.
 * - **Parent-before-child ordering is free.** React Flow requires a parent to
 *   precede its children in the nodes array; real nodes already come first,
 *   and the projection is appended.
 *
 * ## Refusals
 *
 * Two refusals, and both are load-bearing. A **cycle** would recurse forever,
 * so it is a correctness rule rather than a taste one. **Empty** is a real
 * "nothing to draw". The third — *too-large* — is now only a render-cost
 * ceiling (`MAX_CHILD_NODES`); it used to also refuse on the child's pixel
 * span, and that check is gone. The refusal carries its reason so the tile can
 * say why instead of silently doing nothing.
 */

import type { Edge } from '@xyflow/react';

import { edgeId, type CanvasNode } from '../convert';
import { TILE_BLEED, TILE_SIZE } from '../canvas/tiles';
import type { FlowDefinition, NodeManifest } from '../types';

/** Room between the child's bounding box and the frame's edge. Exported because
 *  it is half of the frame's coordinate system, and `subflow-edit.ts` has to
 *  place a child's steps in exactly the same space this does. */
export const FRAME_PADDING = 24;
/** The frame's left inset for a child's steps: the padding, plus the room the
 *  leftmost tile's name needs to the left of its own box. A frame padded on the
 *  tile box alone clips every edge tile's label — see `TILE_BLEED`. */
export const FRAME_INSET_X = FRAME_PADDING + TILE_BLEED.left;
/** The header strip: the child's name, its step count, and the collapse and
 *  edit controls. Also the frame's only drag handle. */
export const FRAME_HEADER = 56;
/** The frame's top inset: below the header, then the same padding the sides
 *  get. The header alone used to be it, which sat the child's first row flat
 *  against the header's bottom rule with nothing between them. */
export const FRAME_INSET_Y = FRAME_HEADER + FRAME_PADDING;

/**
 * The render-cost ceiling, and nothing more than that.
 *
 * It used to be 12, with the reason "above this the frame stops being a preview
 * and starts being a second canvas". Under the frame **is** a second canvas,
 * deliberately — so that reason is gone, and what is left is only how many
 * tiles the browser should be asked to paint inside one frame. 12 refused most
 * real workflows: a flow of twenty steps is ordinary, and a canvas that answers
 * "expand" with "too big" on the ordinary case has not shipped the feature.
 *
 * The geometry caps that sat beside it (900×700px of child span) are **gone**
 * rather than re-thresholded. A child laid out sparsely is not a child that is
 * too big, and with auto-fit on expand the frame's pixel span stopped being a
 * reason to refuse anything — the viewport moves to meet it.
 */
const MAX_CHILD_NODES = 100;

/** The id of a projected child node. Real ids are minted as `{base}_{n}`
 *  (`convert.ts::newNodeInstance`) and can never collide with a prefixed
 *  namespace, which is what lets `graphToFlow` strip by prefix alone. */
export function subflowNodeId(stepId: string, childNodeId: string): string {
  return `sub:${stepId}:${childNodeId}`;
}

/** The inverse of `subflowNodeId`, for a click handler that has only the id.
 *  Step ids cannot contain `:` (they are `{base}_{n}`), so the first two
 *  segments are unambiguous and the rest is the child's own id. */
export function parseSubflowNodeId(
  id: string,
): { stepId: string; childNodeId: string } | null {
  if (!id.startsWith('sub:')) return null;
  const rest = id.slice('sub:'.length);
  const split = rest.indexOf(':');
  if (split <= 0) return null;
  return { stepId: rest.slice(0, split), childNodeId: rest.slice(split + 1) };
}

export function subflowEdgeId(stepId: string, childEdgeId: string): string {
  return `subedge:${stepId}:${childEdgeId}`;
}

/** The inverse of `subflowEdgeId`. Split on the first `:` after the prefix, the
 *  same rule `parseSubflowNodeId` uses and safe for the same reason: a step id
 *  is minted `{base}_{n}` and cannot contain a colon, while a child edge id
 *  (`{from}.{port}->{to}.{port}`) is built from node ids that cannot either. */
export function parseSubflowEdgeId(
  id: string,
): { stepId: string; childEdgeId: string } | null {
  if (!id.startsWith('subedge:')) return null;
  const rest = id.slice('subedge:'.length);
  const split = rest.indexOf(':');
  if (split <= 0) return null;
  return { stepId: rest.slice(0, split), childEdgeId: rest.slice(split + 1) };
}

/** True for anything this module projects. Defined in `projection-ids`
 *  alongside every other prefix `graphToFlow` strips, and wired into the same
 *  two places as its member counterpart: the strip, and `member-dims`'s
 *  change partition. */
export { isSubflowProjectionId } from '../projection-ids';

export type SubflowRefusal =
  /** The child (transitively) runs the flow being expanded. */
  | 'cycle'
  /** Big enough that the frame would swallow the canvas. */
  | 'too-large'
  /** Nothing to draw — a child with no steps yet. */
  | 'empty';

export type SubflowProjection =
  | {
      readonly kind: 'expanded';
      /** The size to give the step's own node, so it becomes the frame. */
      readonly width: number;
      readonly height: number;
      readonly nodes: CanvasNode[];
      readonly edges: Edge[];
    }
  | { readonly kind: 'refused'; readonly reason: SubflowRefusal };

/** The child's own coordinate that sits at the frame's top-left. Captured when
 *  a frame expands and held for that expansion — see `projectSubflow`. */
export interface FrameOrigin {
  readonly x: number;
  readonly y: number;
}

/** Where the frame would sit if it were being opened fresh: the child's
 *  bounding-box minimum. Called once, on expand; after that the captured value
 *  is passed back in and this is not consulted again. */
export function frameOriginFor(child: FlowDefinition): FrameOrigin {
  const nodes = child.nodes ?? [];
  if (nodes.length === 0) return { x: 0, y: 0 };
  return {
    x: Math.min(...nodes.map((node) => node.position[0])),
    y: Math.min(...nodes.map((node) => node.position[1])),
  };
}

/**
 * The inverse of the position transform `projectSubflow` applies: a projected
 * node's frame-relative position back to the coordinate the child stores.
 *
 * It lives next to the forward transform on purpose. These two are the only
 * places the frame's coordinate system is expressed, they must stay exact
 * inverses of each other, and a drag that saves at an offset is the kind of
 * bug that looks like "the canvas moved my steps a bit" rather than like a
 * broken conversion.
 */
/**
 * The child's stored coordinate → its position inside the frame. The forward
 * half of the pair `childPositionFor` inverts.
 *
 * Exported because it had been open-coded in three places — here, and twice in
 * `subflow-edit.ts` — which is exactly the drift the note below warns about: it
 * survived unnoticed until `FRAME_INSET_X` widened the frame and only two of
 * the three moved.
 */
export function framePositionFor(stored: readonly [number, number], origin: FrameOrigin) {
  return {
    x: stored[0] - origin.x + FRAME_INSET_X,
    y: stored[1] - origin.y + FRAME_INSET_Y,
  };
}

export function childPositionFor(
  relative: { x: number; y: number },
  origin: FrameOrigin,
): [number, number] {
  return [relative.x + origin.x - FRAME_INSET_X, relative.y + origin.y - FRAME_INSET_Y];
}

/**
 * Project `child` into a frame anchored on the step `stepId`.
 *
 * `ancestors` is every flow already open above this one — the expanding flow
 * included. A child that appears in it is refused: the engine bounds nesting
 * at three levels, but a cycle would recurse until the browser gave up, and
 * "expand" is not the moment to discover your flow references itself.
 *
 * ## Why `origin` is an argument and not derived here
 *
 * It used to be derived, every render, as the child's bounding-box minimum.
 * That is correct exactly as long as nothing inside the frame can move. The
 * moment a child node becomes draggable it stops being correct in the worst
 * way: drag a node left past the current minimum and the minimum *becomes that
 * node's position, mid-drag*. Every other node in the frame is positioned
 * relative to it, so they all lurch sideways by the same amount — a visible
 * jump, on a gesture, with no error anywhere.
 *
 * So the origin is captured when the frame expands and held for the lifetime of
 * that expansion. Re-expanding recaptures, which is what keeps a child laid out
 * somewhere new from framing loosely forever.
 *
 * The frame's **size** still grows to fit: it is the maximum extent measured
 * *from the origin*, not the min-to-max span. A node dragged outside the
 * original box therefore enlarges the frame rather than shifting it.
 */
export function projectSubflow({
  stepId,
  childFlowId,
  child,
  manifests,
  ancestors,
  origin,
}: {
  stepId: string;
  childFlowId: string;
  child: FlowDefinition;
  manifests: Map<string, NodeManifest>;
  ancestors: ReadonlySet<string>;
  /** Captured on expand. Omitted only by callers projecting a frame that is
   *  being opened this instant, where "now" and "on expand" are the same. */
  origin?: FrameOrigin;
}): SubflowProjection {
  if (ancestors.has(childFlowId)) return { kind: 'refused', reason: 'cycle' };

  const childNodes = child.nodes ?? [];
  if (childNodes.length === 0) return { kind: 'refused', reason: 'empty' };
  if (childNodes.length > MAX_CHILD_NODES) return { kind: 'refused', reason: 'too-large' };

  /* Positions are taken as saved and normalised to the frame's origin, so the
     child reads the way its author laid it out. Nothing is re-laid-out: a
     preview that arranges the steps differently from the editor it opens is a
     preview of a flow that does not exist. */
  const { x: originX, y: originY } = origin ?? frameOriginFor(child);
  const xs = childNodes.map((node) => node.position[0]);
  const ys = childNodes.map((node) => node.position[1]);
  /* Extent from the pinned origin, not the min-to-max span: a node dragged
     above or left of the origin has to make the frame *bigger*, never move it.
     `Math.max(0, …)` because such a node's offset is negative, and a frame is
     never smaller than the origin it is anchored at. */
  const spanX = Math.max(0, Math.max(...xs) - originX) + TILE_SIZE;
  const spanY = Math.max(0, Math.max(...ys) - originY) + TILE_SIZE;

  const nodes: CanvasNode[] = childNodes.map((instance) => ({
    id: subflowNodeId(stepId, instance.id),
    type: 'tamtree',
    /* Positions inside a group are relative to the parent (React Flow's
       `extent: 'parent'` contract), which is why they are normalised rather
       than absolute. */
    position: framePositionFor(instance.position, { x: originX, y: originY }),
    parentId: stepId,
    extent: 'parent',
    /* Reverses the phase-2 decision this projection was built on ("editing
       always drills in"). A child's steps are selected, configured and moved
       **here**, in the parent's canvas; drilling in is still available from the
       frame header's own link, but it is now the deliberate way out rather than
       the only way to edit.

       Two consequences worth stating rather than discovering:

       - **A touch inside a frame now drags a step instead of panning.** That
         was a real property of the old `draggable: false`. The frame's header
         is still its own `dragHandle`, so dragging the *frame* is unaffected,
         but panning from inside a frame now means the hand tool's pane or
         space-hold.
       - `extent: 'parent'` stays, so a step cannot be dragged out of its frame.
         Leaving would mean moving between documents, and there is no such
         gesture — refuses even an *edge* across that boundary.

       Editable frames complete it: a child's steps connect, delete and accept new
       neighbours here too. What still cannot cross the frame is a *connection*
       to another document — refuses that, and `isValidConnection` is where. */
    draggable: true,
    selectable: true,
    connectable: true,
    deletable: true,
    /* React Flow v12 hides a node until it has dimensions, and cannot
       retain *measured* dimensions across renders for re-projected objects
       (fresh references every render). Without these the whole frame would be
       `visibility:hidden` forever — the same trap `member-dims.ts` documents.
       The tile is a fixed `TILE_SIZE`×`TILE_SIZE` box, so these are exact,
       not estimates. */
    initialWidth: TILE_SIZE,
    initialHeight: TILE_SIZE,
    /* Above the frame they sit in, which is itself lifted above the parent's
       other nodes so its header stays reachable. */
    zIndex: 2,
    data: {
      instance,
      manifest: manifests.get(instance.type),
      runStatus: 'idle' as const,
    },
  }));

  const edges: Edge[] = (child.connections ?? []).map((connection) => ({
    id: subflowEdgeId(stepId, edgeId(connection)),
    source: subflowNodeId(stepId, connection.from_node),
    target: subflowNodeId(stepId, connection.to_node),
    sourceHandle: `out-${connection.from_port ?? 'main'}`,
    targetHandle: `in-${connection.to_port ?? 'main'}`,
    type: 'data',
    /* The child's own wiring, and editable here like everything else inside the
       frame. It used to be drawn read-only, on the rule that editing a
       child meant drilling into it — the rule inline subflows reverse. A
       reconnect is still bounded by `isValidConnection`, so an edge cannot be
       re-aimed *out* of its own document any more than one can be drawn there. */
    selectable: true,
    deletable: true,
    focusable: true,
    reconnectable: true,
  }));

  return {
    kind: 'expanded',
    /* Padding on both sides *plus* what the edge tiles draw outside their own
       boxes: a name hangs off each end and the last step's `+` sits past its
       right edge. Sizing on `spanX` alone put both outside the frame. */
    width: FRAME_INSET_X + spanX + TILE_BLEED.right + FRAME_PADDING,
    height: FRAME_INSET_Y + spanY + TILE_BLEED.bottom + FRAME_PADDING,
    nodes,
    edges,
  };
}
