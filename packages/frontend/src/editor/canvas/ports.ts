/**
 * Port-type rules, mirroring the engine's `graph._check_connection`
 * exactly: data ports (`main`/`error`) may feed `main` inputs; `ai_*` ports
 * are cluster attachments and connect only to their own type.
 */

import type { PortType } from '../types';

/** The ports data actually flows along, as opposed to the `ai_*` cluster
 *  attachments. Exported because "is this a data connection?" is the same
 *  question in the node's port layout, the edge insert affordance and the
 *  topological sort — and three private copies of the set is how those three
 *  answers drift apart. */
export const DATA_PORT_TYPES: ReadonlySet<PortType> = new Set(['main', 'error']);

export function arePortsCompatible(fromType: PortType, toType: PortType): boolean {
  if (DATA_PORT_TYPES.has(fromType) || DATA_PORT_TYPES.has(toType)) {
    return DATA_PORT_TYPES.has(fromType) && toType === 'main';
  }
  return fromType === toType;
}

/** Handle accent per port type — status colors stay reserved for state.
 *  `main` moved to the canvas-scoped `--port-in` token (was
 *  `--ink-3`) — "Workflow Canvas 03"'s own literal port grey, taken as a
 *  fixed drawing-accent decision rather than bent to match an existing
 *  text-contrast token. Only the *in* direction ever reads this; the *out*
 *  data port takes the tile's category ink instead (`TamtreeNode.tsx`). */
export const PORT_COLORS: Record<PortType, string> = {
  main: 'var(--port-in)',
  error: 'var(--danger)',
  ai_model: 'var(--brand)',
  ai_tool: 'var(--brand)',
  ai_memory: 'var(--brand)',
  ai_knowledge: 'var(--brand)',
  ai_persona: 'var(--brand)',
  ai_skill: 'var(--brand)',
  ai_guardrail: 'var(--brand)',
};
