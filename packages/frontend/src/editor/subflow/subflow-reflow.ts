/**
 * subflow-reflow — making room for a frame, without moving anything.
 *
 * Expanding a sub-workflow swaps a 60×60 tile for a frame several hundred
 * pixels across (`subflow-projection.ts`). Until now nothing moved to meet it:
 * the frame simply painted over whatever sat to its right, won the overlap on
 * `zIndex`, and the steps after it were unreachable until you collapsed it
 * again. The frame *had* to win — a neighbour drawn on top of it covers the
 * frame's own header and takes the collapse button with it — so the overlap was
 * never a bug to undo. The reflow is what was missing.
 *
 * ## Display-only, like every other projection here
 *
 * The shift is applied to the **display** node and never written back to
 * `definition.nodes` (the same law states for projected nodes). Three
 * things fall out of that and all three are the point:
 *
 * - Collapsing restores the original layout for free — there is nothing to undo
 *   because nothing was done.
 * - Expanding a frame does not dirty the flow. Opening something to look at it
 *   is not an edit, and a canvas that asks you to save after a *view* action has
 *   told you it changed your workflow when it did not.
 * - The saved coordinates stay the ones the author laid out, so a second person
 *   opening the flow sees what the first person drew.
 *
 * The cost is that display and stored coordinates now differ, and every place
 * that crosses between them has to say so. `FlowCanvas` keeps one offsets map
 * and applies it at exactly those crossings — the display graph, the inverse on
 * every position change (or a drag would silently save the shifted coordinate),
 * frame hit-testing, and the fit-on-expand.
 *
 * ## Why membership is pinned at expand
 *
 * *Which* nodes a frame pushes aside is captured when the frame opens and held
 * for that expansion. It is deliberately **not** re-derived from live positions
 * each render, for the same reason `projectSubflow` pins the frame's origin
 * rather than deriving it: a rule of the form "everything currently right of the
 * step" changes its own answer while you drag. Drag a shifted node leftwards
 * past the step and it would leave the set mid-gesture, losing its offset and
 * lurching `dx` sideways under the cursor — a visible jump, on a gesture, with
 * no error anywhere.
 *
 * The *amount* stays live. It is read off the frame's current size every render,
 * so adding a step inside a child grows the frame and the neighbours make room
 * for it in the same frame of animation.
 *
 * Nodes created while a frame is open inherit their anchor's membership
 * (`inheritMembership`), which is what keeps "the new step appears beside the
 * one you pressed `+` on" true on screen and not only in the stored layout.
 */

import { TILE_SIZE } from '../canvas/tiles';

/** A point in either coordinate space. Which one is always named at the call
 *  site, because nothing about the shape says. */
export interface Point {
  readonly x: number;
  readonly y: number;
}

/** The size the projection gave a frame — `SubflowProjection`'s own width and
 *  height, narrowed to what the reflow needs. */
export interface FrameExtent {
  readonly width: number;
  readonly height: number;
}

/** The nodes one expanded frame pushes aside. Two sets rather than one, because
 *  a node beside the frame moves only in x and a node beneath it only in y —
 *  shifting both would send a node diagonally away from a frame that grew in a
 *  single direction. */
export interface ReflowMembership {
  readonly right: ReadonlySet<string>;
  readonly below: ReadonlySet<string>;
}

const NO_OFFSET: Point = { x: 0, y: 0 };

/**
 * Which of the parent's nodes the frame on `stepId` will push aside — captured
 * once, when the frame expands.
 *
 * Strictly greater, so a node sharing the step's x (a branch drawn directly
 * below it, say) is left where it is: the frame does not extend leftwards, and
 * a node level with its left edge is not in the way.
 */
export function frameMembership(
  stepId: string,
  nodes: readonly { readonly id: string; readonly position: Point }[],
): ReflowMembership {
  const step = nodes.find((node) => node.id === stepId);
  if (!step) return { right: new Set(), below: new Set() };
  const right = new Set<string>();
  const below = new Set<string>();
  for (const node of nodes) {
    if (node.id === stepId) continue;
    if (node.position.x > step.position.x) right.add(node.id);
    if (node.position.y > step.position.y) below.add(node.id);
  }
  return { right, below };
}

/**
 * The display-only shift each node carries, summed over every open frame.
 *
 * Summed rather than maxed so two expanded sub-workflows compose: a node to the
 * right of both is pushed clear of both. A frame that is itself to the right of
 * another is in that one's set too, so it moves with its neighbours and the
 * frames never overlap each other either.
 *
 * Only nodes that actually move appear in the map; everything else reads
 * `NO_OFFSET` through `offsetOf`.
 */
export function reflowOffsets(
  extents: ReadonlyMap<string, FrameExtent>,
  members: ReadonlyMap<string, ReflowMembership>,
): ReadonlyMap<string, Point> {
  const offsets = new Map<string, { x: number; y: number }>();
  const bump = (id: string, dx: number, dy: number) => {
    const current = offsets.get(id);
    if (current) {
      current.x += dx;
      current.y += dy;
    } else {
      offsets.set(id, { x: dx, y: dy });
    }
  };
  for (const [stepId, extent] of extents) {
    const membership = members.get(stepId);
    if (!membership) continue;
    /* The frame's extra extent over the tile it replaced — that is the room the
       neighbours have to give up, not the frame's whole size. `Math.max(0, …)`
       because a frame around a single step can be narrower than the tile it
       replaced, and a *negative* shift would drag the flow in on itself. */
    const dx = Math.max(0, extent.width - TILE_SIZE);
    const dy = Math.max(0, extent.height - TILE_SIZE);
    if (dx > 0) for (const id of membership.right) bump(id, dx, 0);
    if (dy > 0) for (const id of membership.below) bump(id, 0, dy);
  }
  return offsets;
}

export function offsetOf(offsets: ReadonlyMap<string, Point>, nodeId: string): Point {
  return offsets.get(nodeId) ?? NO_OFFSET;
}

/** Stored coordinate → what is on screen. */
export function toDisplay(position: Point, offset: Point): Point {
  return { x: position.x + offset.x, y: position.y + offset.y };
}

/** What is on screen → the coordinate to store. The exact inverse of
 *  `toDisplay`, and it has to stay that way: a drag that commits at an offset
 *  looks like "the canvas moved my steps a bit" rather than like a broken
 *  conversion, and it is only visible once the frame collapses. */
export function toStored(position: Point, offset: Point): Point {
  return { x: position.x - offset.x, y: position.y - offset.y };
}

/**
 * Give `nodeId` every membership `anchorId` holds.
 *
 * A node added while a frame is open — `+` on a step, a duplicate, the loop that
 * replaces an extracted chain — takes its stored position from an anchor that
 * may itself be shifted. Without inheriting the anchor's memberships the new
 * node would be laid out beside where the anchor is *stored* and drawn `dx` away
 * from where the anchor is *seen*, which on a wide frame means landing inside it.
 *
 * Mutates in place: the caller owns a ref holding one entry per open frame, and
 * this is a correction to that ref rather than a new derivation of it. Adding to
 * a set is idempotent, so StrictMode's double invocation is harmless.
 */
export function inheritMembership(
  members: Map<string, ReflowMembership>,
  anchorId: string,
  nodeId: string,
): void {
  for (const membership of members.values()) {
    if (membership.right.has(anchorId)) (membership.right as Set<string>).add(nodeId);
    if (membership.below.has(anchorId)) (membership.below as Set<string>).add(nodeId);
  }
}
