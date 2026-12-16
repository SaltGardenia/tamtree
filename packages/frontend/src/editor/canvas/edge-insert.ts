/**
 * Putting a step *into* a connection that already exists.
 *
 * Everything about the splice that can be decided without a browser lives here,
 * because none of it can be tested in one: React Flow renders no edges under
 * jsdom (it needs measured handle bounds, and jsdom measures nothing), so the
 * hover affordance and the popup that follows it are e2e-only. The arithmetic —
 * which steps may be inserted, where the new tile goes, which edges survive —
 * is pure, and is pinned here.
 *
 * ## What a splice is
 *
 * Given `A.out → B.in` and a chosen step `N`, the splice removes that edge and
 * adds `A.out → N.main` and `N.main → B.in`. Three things make it subtler than
 * that sentence:
 *
 * - **The upstream port is known, the downstream one is not.** The edge tells
 *   us which of `A`'s outputs was feeding `B`, so the first half is exact. The
 *   second half depends on `N` having a `main` output — and an If, a Switch and
 *   an Approval do not. They have `true`/`false`, `0…3`, `approved`/`rejected`,
 *   and picking one for the user would silently wire the flow *wrong* while
 *   looking like help. So the second half is left for the user to draw, with a
 *   prompt saying so.
 * - **Two steps wired "and then" sit one slot apart**, which is not enough room
 *   for a third. Dropping the new tile at the midpoint of a tight pair stacks
 *   three tiles on 170px. So the downstream half of the flow slides right to
 *   open a slot (see `insertLayout`).
 * - **It has to be one undo entry.** That is a `FlowCanvas` concern
 *   (`pendingCommit`), but it is why the node id is minted by the caller and
 *   passed in here rather than being invented mid-update: the edges cannot be
 *   built until the id exists, and reading it back out of a state updater is
 *   exactly the race that splits the splice into two history entries.
 */

import type { Edge } from '@xyflow/react';
import { createContext, useContext } from 'react';

import { edgeId } from '../convert';
import { DATA_PORT_TYPES } from './ports';
import { NODE_SLOT_W, TILE_SIZE } from './tiles';
import type { NodeManifest, PortType } from '../types';

/** The connection a "+" was clicked on: enough to rebuild both halves. */
export interface EdgeInsertTarget {
  edgeId: string;
  source: string;
  sourcePort: string;
  target: string;
  targetPort: string;
}

/** How the canvas asks for the picker, from inside a `DataEdge`. `null` when
 *  no canvas is listening (a bare-rendered edge in a test) or while the
 *  composer holds the soft freeze. */
export const EdgeInsertContext = createContext<((target: EdgeInsertTarget) => void) | null>(null);

export function useEdgeInsert() {
  return useContext(EdgeInsertContext);
}

/**
 * Whether an edge can host an insert at all: **main data flow only**.
 *
 * `ai_*` ports are cluster attachments — a 1:1 reference from an Agent to its
 * model or its memory — not a chain with a middle. There is no such thing as
 * "a step between an agent and its model", so those edges get no affordance
 * rather than a "+" that opens a popup with nothing in it.
 */
export function isInsertableEdge(
  sourcePortType: PortType | undefined,
  targetPortType: PortType | undefined,
): boolean {
  if (!sourcePortType || !targetPortType) return false;
  return DATA_PORT_TYPES.has(sourcePortType) && DATA_PORT_TYPES.has(targetPortType);
}

const MAIN = 'main';

/** The ports a splice would use on the inserted step. `out: null` means it has
 *  no single obvious "and then" — the downstream half is the user's to draw. */
export function insertPorts(manifest: NodeManifest): { in: string | null; out: string | null } {
  const has = (ports: NodeManifest['inputs'], name: string) =>
    ports.some((port) => port.name === name && DATA_PORT_TYPES.has(port.type));
  return {
    in: has(manifest.inputs, MAIN) ? MAIN : null,
    out: has(manifest.outputs, MAIN) ? MAIN : null,
  };
}

/**
 * Why this step can't go in this connection, or `null` when it can.
 *
 * Only one rule, and it is structural rather than by node kind: a step with no
 * `main` input cannot receive what the upstream step is sending, so there is
 * nothing to splice. That covers every trigger (they declare `inputs: []`) and
 * would cover a source-only plugin node without naming one.
 *
 * A step with a `main` input but no `main` output is **not** refused — an If in
 * the middle of a chain is one of the most common edits there is. It splices
 * its upstream half and leaves the downstream to the user; see `insertPorts`.
 */
export function insertEligibility(manifest: NodeManifest): string | null {
  if (insertPorts(manifest).in) return null;
  return manifest.kind === 'trigger'
    ? 'A trigger starts a flow — it can’t sit between two steps.'
    : 'No main input, so nothing can flow into it here.';
}

interface XY {
  x: number;
  y: number;
}

/** Room for source, new step and target, each a slot apart. */
const SPLICE_SPAN = NODE_SLOT_W * 2;

/**
 * Where the new tile lands, and how far the downstream flow must move to make
 * room for it.
 *
 * Three cases, and the middle one is the common one:
 *
 * - **A comfortable gap** (the two steps are already more than two slots
 *   apart, e.g. after a manual drag): straight to the midpoint, nothing moves.
 * - **A tight gap** (the usual — `appendAfter` places steps exactly one slot
 *   apart): the new tile takes the slot right after the source, and everything
 *   downstream slides right by the shortfall. Moving the flow is much less
 *   disorienting than three overlapping tiles, and it is what every graph
 *   editor that supports insertion does.
 * - **A backward edge** (a loop back to an earlier step): there is no "between"
 *   on the x axis to speak of, so the tile drops below the midpoint and nothing
 *   moves. Shifting "downstream" of a cycle would walk the whole flow.
 */
export function insertLayout(from: XY, to: XY): { position: XY; shift: number } {
  const gap = to.x - from.x;
  const y = (from.y + to.y) / 2;
  if (gap <= 0) {
    return { position: { x: (from.x + to.x) / 2, y: y + TILE_SIZE + 40 }, shift: 0 };
  }
  if (gap >= SPLICE_SPAN) {
    return { position: { x: (from.x + to.x) / 2, y }, shift: 0 };
  }
  return { position: { x: from.x + NODE_SLOT_W, y }, shift: SPLICE_SPAN - gap };
}

/**
 * Every node reachable from `rootId` by following edges forward, `rootId`
 * included — the set that slides right when a tight gap is opened.
 *
 * `stopAt` is the upstream node of the splice: a flow that loops back to it
 * must not drag it (and everything before it) along, which would move the
 * whole canvas instead of opening a gap in it. The `seen` set makes cycles
 * terminate.
 */
export function downstreamOf(
  rootId: string,
  edges: Edge[],
  stopAt: ReadonlySet<string>,
): Set<string> {
  const outgoing = new Map<string, string[]>();
  for (const edge of edges) {
    const list = outgoing.get(edge.source);
    if (list) list.push(edge.target);
    else outgoing.set(edge.source, [edge.target]);
  }
  const seen = new Set([rootId]);
  const queue = [rootId];
  while (queue.length > 0) {
    for (const next of outgoing.get(queue.shift()!) ?? []) {
      if (seen.has(next) || stopAt.has(next)) continue;
      seen.add(next);
      queue.push(next);
    }
  }
  return seen;
}

export function dataEdge(from: string, fromPort: string, to: string, toPort: string): Edge {
  return {
    id: edgeId({ from_node: from, from_port: fromPort, to_node: to, to_port: toPort }),
    type: 'data',
    source: from,
    sourceHandle: `out-${fromPort}`,
    target: to,
    targetHandle: `in-${toPort}`,
    // Marks the edge as newly drawn so it reveals itself rather than blinking
    // into place; `DataEdge` turns it into a class, `tokens.css` animates it.
    data: { entering: true },
  };
}

/**
 * The edge list after the splice: the old connection gone, one or two new ones
 * in its place.
 *
 * Rebuilt by id rather than mutated, and any edge that already carries one of
 * the new ids is dropped first — the same connection must never appear twice,
 * and a re-entrant state updater (React StrictMode calls them twice) must
 * produce the same list as a single call.
 */
export function spliceEdges(
  edges: Edge[],
  target: EdgeInsertTarget,
  newNodeId: string,
  ports: { in: string | null; out: string | null },
): Edge[] {
  if (!ports.in) return edges; // refused upstream by `insertEligibility`
  const added = [dataEdge(target.source, target.sourcePort, newNodeId, ports.in)];
  if (ports.out) {
    added.push(dataEdge(newNodeId, ports.out, target.target, target.targetPort));
  }
  const addedIds = new Set(added.map((edge) => edge.id));
  return [
    ...edges.filter((edge) => edge.id !== target.edgeId && !addedIds.has(edge.id)),
    ...added,
  ];
}
