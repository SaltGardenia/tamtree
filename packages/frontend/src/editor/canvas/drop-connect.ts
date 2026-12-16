/**
 * A connection dragged out of an output port and let go over empty canvas
 * opens the step picker; the picked step lands where the drag ended, wired
 * from that port (canvas-replace-step item 4).
 *
 * Before this the drag just snapped back, so "what comes after this branch?"
 * meant: open the picker some other way, find the new step, drag it into
 * place, then draw the connection by hand from a port that only shows on
 * hover. This keeps the gesture the person already started.
 *
 * Pure: what counts as such a drop, where the step goes, and the edge it
 * gets. `FlowCanvas` owns the state.
 */

import { insertPorts } from './edge-insert';
import { DATA_PORT_TYPES } from './ports';
import { TILE_SIZE } from './tiles';
import type { NodeManifest } from '../types';

interface XY {
  x: number;
  y: number;
}

/** What React Flow's `onConnectEnd` reports, narrowed to what this reads. */
export interface ConnectEndState {
  isValid?: boolean | null;
  fromHandle?: { nodeId?: string; id?: string | null; type?: string } | null;
  toHandle?: { nodeId?: string } | null;
}

/** An output port's drag, released over blank canvas at `position` (flow
 *  coordinates, where the new tile's input should sit). */
export interface PortDrop {
  source: string;
  sourcePort: string;
  position: XY;
}

const OUT = 'out-';

/**
 * The drop, or null when this connect-end is not one: a connection that was
 * made, a drag that ended on a handle, a drag that started from an *input*,
 * or a port that isn't a data port (an `ai_*` attachment has nothing to
 * chain).
 *
 * `sourceManifest` is the dragged step's manifest, to read the port's type.
 */
export function portDrop(
  state: ConnectEndState,
  point: XY,
  sourceManifest: NodeManifest | undefined,
): PortDrop | null {
  if (state.isValid || state.toHandle) return null;
  const from = state.fromHandle;
  if (!from?.nodeId || from.type !== 'source') return null;
  const handle = from.id ?? `${OUT}main`;
  const sourcePort = handle.startsWith(OUT) ? handle.slice(OUT.length) : handle;
  const port = sourceManifest?.outputs.find((candidate) => candidate.name === sourcePort);
  if (!port || !DATA_PORT_TYPES.has(port.type)) return null;
  /* The tile's input port is the middle of its left edge: put that under the
     pointer, where the line was being drawn to. */
  return { source: from.nodeId, sourcePort, position: { x: point.x, y: point.y - TILE_SIZE / 2 } };
}

/** Why `manifest` can't be connected from a dropped port, or null when it
 *  can: it needs a `main` input to take what the port sends. */
export function dropEligibility(manifest: NodeManifest): string | null {
  if (insertPorts(manifest).in) return null;
  return manifest.kind === 'trigger'
    ? 'A trigger starts a flow — nothing connects into it.'
    : 'No main input, so nothing can flow into it.';
}

/** The connection the new step gets, in the canvas's edge shape. */
export function dropEdge(
  drop: PortDrop,
  targetId: string,
): { source: string; sourceHandle: string; target: string; targetHandle: string } {
  return {
    source: drop.source,
    sourceHandle: `${OUT}${drop.sourcePort}`,
    target: targetId,
    targetHandle: 'in-main',
  };
}
