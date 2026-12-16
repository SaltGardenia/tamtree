/**
 * Re-aiming a connection that is already on the canvas.
 *
 * Pure over the edge array so the rule can be tested without a canvas: React
 * Flow owns the *gesture* (the anchors, the drag, the validity check), and this
 * owns what the graph becomes when the gesture lands.
 *
 * The one rule worth stating: **an edge's id is its endpoints.** `edgeId` in
 * `convert.ts` is `from.port->to.port`, so an edge that moved and kept its id
 * would serialise back out as the connection it used to be — the canvas would
 * show the new arrow and the saved workflow would keep the old wiring, which is
 * the worst of the available failures because nothing on screen says so.
 */

import type { Connection as RFConnection, Edge } from '@xyflow/react';

import { edgeId } from '../convert';

function portOf(handle: string | null | undefined, prefix: 'in-' | 'out-'): string {
  if (!handle) return 'main';
  return handle.startsWith(prefix) ? handle.slice(prefix.length) : handle;
}

/** The id a connection will have once it exists. */
export function idForConnection(connection: RFConnection): string {
  return edgeId({
    from_node: connection.source,
    from_port: portOf(connection.sourceHandle, 'out-'),
    to_node: connection.target,
    to_port: portOf(connection.targetHandle, 'in-'),
  });
}

/**
 * `edges`, with the edge `oldId` re-aimed at `connection`.
 *
 * Order is preserved — an edge that moves keeps its place in the array, so
 * nothing else on the canvas re-keys around it. Dropping the head onto a
 * connection that already exists is a **merge**: the moved edge takes that id
 * and the edge already sitting there goes, because two edges with one id are
 * one connection in the saved definition however many are drawn.
 *
 * An `oldId` no edge carries returns the array unchanged, which is what makes
 * the caller safe to wire up for synthetic edges it does not own.
 */
export function reconnectEdges(
  edges: Edge[],
  oldId: string,
  connection: RFConnection,
): Edge[] {
  if (!edges.some((edge) => edge.id === oldId)) return edges;
  const id = idForConnection(connection);
  return (
    edges
      /* Whatever was already sitting on the id the moved edge is about to take
         goes first. `|| edge.id === oldId` is the no-op case — dropping an
         endpoint back where it came from, which must leave the edge alone
         rather than delete it. */
      .filter((edge) => edge.id !== id || edge.id === oldId)
      .map((edge) =>
        edge.id === oldId
          ? {
              ...edge,
              id,
              source: connection.source,
              target: connection.target,
              sourceHandle: connection.sourceHandle,
              targetHandle: connection.targetHandle,
            }
          : edge,
      )
  );
}
