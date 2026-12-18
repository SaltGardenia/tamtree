/**
 * The step rail — previous · current · next — and the
 * input it carries forward.
 *
 * Moving to the next step hands it the current step's latest attempt as its
 * input, passed inline to Test step, so you fix a step and move on
 * without running the flow. A branch or a join offers its neighbours as a
 * menu, by port.
 */
import { useSyncExternalStore } from 'react';

import { portOf } from '../run/run-graph';

export interface RailStep {
  id: string;
  /** The port the data travels on: the source's output port for a next
   *  step, the source's port feeding this one for a previous step. */
  port: string;
}

export interface Rail {
  previous: RailStep[];
  next: RailStep[];
}

interface EdgeLike {
  source: string;
  target: string;
  sourceHandle?: string | null;
}

/** Data edges only: `ai_*` handles are cluster attachments, not sequence. */
export function railFor(nodeId: string, edges: readonly EdgeLike[]): Rail {
  const data = edges.filter((edge) => !(edge.sourceHandle ?? '').startsWith('ai_'));
  // The handle is `out-main` / `out-true`; ports are keyed by name (`main`).
  const port = (edge: EdgeLike) => portOf(edge.sourceHandle);
  return {
    previous: data
      .filter((edge) => edge.target === nodeId)
      .map((edge) => ({ id: edge.source, port: port(edge) })),
    next: data
      .filter((edge) => edge.source === nodeId)
      .map((edge) => ({ id: edge.target, port: port(edge) })),
  };
}

/** ⌥[ / ⌥] → the direction to move. */
export function railDirection(event: { key: string; code?: string; altKey: boolean; metaKey: boolean; ctrlKey: boolean }): 'previous' | 'next' | null {
  if (!event.altKey || event.metaKey || event.ctrlKey) return null;
  if (event.code === 'BracketLeft' || event.key === '[') return 'previous';
  if (event.code === 'BracketRight' || event.key === ']') return 'next';
  return null;
}

export interface CarriedInput {
  from: string;
  dryRun: boolean;
  items: Array<Record<string, unknown>>;
}

const carried = new Map<string, CarriedInput>();
const listeners = new Set<() => void>();
const key = (flowId: string, nodeId: string) => `${flowId}:${nodeId}`;

export function carryInput(flowId: string, nodeId: string, input: CarriedInput): void {
  carried.set(key(flowId, nodeId), input);
  for (const listener of listeners) listener();
}

export function dropCarriedInput(flowId: string, nodeId: string): void {
  if (carried.delete(key(flowId, nodeId))) for (const listener of listeners) listener();
}

export function carriedInput(flowId: string | undefined, nodeId: string): CarriedInput | undefined {
  return flowId ? carried.get(key(flowId, nodeId)) : undefined;
}

export function useCarriedInput(flowId: string | undefined, nodeId: string): CarriedInput | undefined {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => carriedInput(flowId, nodeId),
  );
}

export function clearCarriedInputs(): void {
  carried.clear();
  for (const listener of listeners) listener();
}
