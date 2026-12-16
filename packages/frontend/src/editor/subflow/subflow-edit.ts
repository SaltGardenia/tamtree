/**
 * subflow-edit — applying canvas changes to a child flow's own document.
 *
 * `partitionCanvasChanges` routes a projected node's changes here, keyed by the
 * step whose frame they happened in and stripped back to the child's own node
 * ids. This turns them into a new `FlowDefinition` for that child.
 *
 * **React Flow's reducer does the work.** `applyNodeChanges` already knows what
 * a `position` change means mid-drag versus on drag-stop, what `remove` does,
 * and how `select` interacts with a multi-selection. Reimplementing that here
 * would be a second, subtly different set of semantics for the same events —
 * the child's canvas would drift from the parent's in exactly the ways nobody
 * writes a test for. So the child's steps are lifted into the shape React Flow
 * expects, run through its reducer, and written back.
 *
 * The frame's coordinate system is *called*, never repeated: `framePositionFor`
 * going in, `childPositionFor` coming out, both owned by the projection. This
 * module used to open-code the forward half, and it drifted the moment the frame
 * was widened to hold the tiles' labels — a copy that is off by 45px moves every
 * step in every child by 45px per drag.
 *
 * **Coordinates cross a boundary here.** A projected node's position is
 * relative to its frame (React Flow's `extent: 'parent'` contract); the child
 * stores absolute coordinates of its own. Those two functions are the one
 * conversion and the exact inverse of each other — see the note there about why
 * a drag that saves at an offset is worse than one that fails outright.
 *
 * Pure and React-free.
 */

import { applyNodeChanges, type Node, type NodeChange } from '@xyflow/react';

import { edgeId, newNodeInstance } from '../convert';

import {
  childPositionFor,
  framePositionFor,
  type FrameOrigin,
} from './subflow-projection';
import type { FlowDefinition, NodeInstance, NodeManifest } from '../types';

/** The minimum React Flow needs to reduce a change: an id and a position. The
 *  child's real node data never comes along, because nothing in the reducer
 *  reads it and copying it would invite someone to start editing it here. */
type PositionalNode = Node<Record<string, unknown>>;

function toRelative(instance: NodeInstance, origin: FrameOrigin): PositionalNode {
  /* `framePositionFor`, not the arithmetic again. This used to be a third copy
     of the frame's coordinate system and it silently fell out of step the moment
     the frame was widened to hold the tiles' labels. */
  return { id: instance.id, position: framePositionFor(instance.position, origin), data: {} };
}

/**
 * Apply routed changes to `child`, returning a new definition — or the SAME one
 * when nothing the document cares about changed.
 *
 * Returning the same reference matters: it is what stops a pure hover or a
 * measurement echo from marking a child dirty, and what keeps the undo stack's
 * snapshots shallow (`history.ts`).
 */
export function applyChildChanges(
  child: FlowDefinition,
  changes: NodeChange<PositionalNode>[],
  origin: FrameOrigin,
): FlowDefinition {
  const instances = child.nodes ?? [];
  if (instances.length === 0 || changes.length === 0) return child;

  /* Only changes that can alter the stored document. `dimensions` is a
     measurement React Flow made about the DOM and `select` is view state the
     canvas owns — neither is an edit, and treating them as one would mark a
     child dirty for looking at it. */
  const structural = changes.filter(
    (change) => change.type === 'position' || change.type === 'remove' || change.type === 'replace',
  );
  if (structural.length === 0) return child;

  const before = instances.map((instance) => toRelative(instance, origin));
  const after = applyNodeChanges(structural, before);

  const positions = new Map(after.map((node) => [node.id, node.position]));
  let changed = after.length !== instances.length;
  const nodes: NodeInstance[] = [];
  for (const instance of instances) {
    const position = positions.get(instance.id);
    if (!position) {
      changed = true; // removed by the reducer
      continue;
    }
    const [x, y] = childPositionFor(position, origin);
    if (x === instance.position[0] && y === instance.position[1]) {
      nodes.push(instance);
      continue;
    }
    changed = true;
    nodes.push({ ...instance, position: [x, y] });
  }
  if (!changed) return child;

  const remaining = new Set(nodes.map((instance) => instance.id));
  return {
    ...child,
    nodes,
    /* A removed step takes its wiring with it. Left behind, a connection naming
       a node that is gone saves cleanly and fails at run time with "unknown
       node" — the same failure the parent's rename path is written to avoid. */
    connections: (child.connections ?? []).filter(
      (connection) => remaining.has(connection.from_node) && remaining.has(connection.to_node),
    ),
    nodes_in_order: (child.nodes_in_order ?? []).filter((id) => remaining.has(id)),
  };
}

/** The port a React Flow handle id names — `out-main` / `in-failed` → `main` /
 *  `failed`. Mirrors `handleName` in `FlowCanvas`; a child's connections are
 *  stored in exactly the same shape as the parent's. */
function portName(handle: string | null | undefined, prefix: 'out-' | 'in-'): string {
  if (!handle) return 'main';
  return handle.startsWith(prefix) ? handle.slice(prefix.length) : handle;
}

/** A connection the canvas drew, in the child's own terms. */
export interface ChildConnection {
  readonly fromNode: string;
  readonly fromHandle: string | null | undefined;
  readonly toNode: string;
  readonly toHandle: string | null | undefined;
}

function asConnection(connection: ChildConnection) {
  return {
    from_node: connection.fromNode,
    from_port: portName(connection.fromHandle, 'out-'),
    to_node: connection.toNode,
    to_port: portName(connection.toHandle, 'in-'),
  };
}

/**
 * Add a connection to a child's definition.
 *
 * Idempotent: drawing an edge that already exists returns the same definition,
 * so a duplicated gesture cannot put two identical rows in `connections` — the
 * canvas would draw one edge over the other and the flow would run the step
 * twice.
 */
export function connectInChild(child: FlowDefinition, connection: ChildConnection): FlowDefinition {
  const row = asConnection(connection);
  const existing = child.connections ?? [];
  if (
    existing.some(
      (candidate) =>
        candidate.from_node === row.from_node &&
        candidate.from_port === row.from_port &&
        candidate.to_node === row.to_node &&
        candidate.to_port === row.to_port,
    )
  ) {
    return child;
  }
  return { ...child, connections: [...existing, row] };
}

/** Re-aim an existing connection. The old row is identified by the id the
 *  projection minted it under (`edgeId`), which is how the canvas names it. */
export function reconnectInChild(
  child: FlowDefinition,
  oldChildEdgeId: string,
  connection: ChildConnection,
): FlowDefinition {
  const existing = child.connections ?? [];
  if (!existing.some((candidate) => edgeId(candidate) === oldChildEdgeId)) return child;
  const row = asConnection(connection);
  const moved = edgeId(row);
  const kept = existing.filter(
    (candidate) =>
      /* Whatever already sits on the id the moved edge is about to take goes
         first — the same rule `edge-reconnect.ts` applies to the parent, and the
         `=== oldChildEdgeId` case is dropping an endpoint back where it came
         from, which must leave the edge alone rather than delete it. */
      edgeId(candidate) !== moved || edgeId(candidate) === oldChildEdgeId,
  );
  return {
    ...child,
    connections: kept.map((candidate) => (edgeId(candidate) === oldChildEdgeId ? row : candidate)),
  };
}

/** Remove connections by the ids the projection minted them under. */
export function deleteEdgesInChild(
  child: FlowDefinition,
  childEdgeIds: readonly string[],
): FlowDefinition {
  const doomed = new Set(childEdgeIds);
  const existing = child.connections ?? [];
  const kept = existing.filter((candidate) => !doomed.has(edgeId(candidate)));
  return kept.length === existing.length ? child : { ...child, connections: kept };
}

/** Add a step to a child, at a position already converted to the child's own
 *  coordinates. Ids are minted against the **child's** existing ids: they only
 *  have to be unique within that document, because `sub:{stepId}:` namespaces
 *  them on the canvas. Minting against the parent's would put parent-derived
 *  ids into somebody else's stored flow. */
export function addStepToChild(
  child: FlowDefinition,
  manifest: NodeManifest,
  position: [number, number],
): { definition: FlowDefinition; instance: NodeInstance } {
  const existing = new Set((child.nodes ?? []).map((instance) => instance.id));
  const instance = newNodeInstance(manifest, { x: position[0], y: position[1] }, existing);
  return {
    definition: {
      ...child,
      nodes: [...(child.nodes ?? []), instance],
      nodes_in_order: [...(child.nodes_in_order ?? []), instance.id],
    },
    instance,
  };
}
