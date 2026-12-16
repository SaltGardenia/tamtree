/**
 * Every Test step is an **attempt**, kept in the
 * editor's memory for the session — newest 20 per step — and never in the
 * runs panel. A page reload starts fresh (revisit if builders lose work).
 */
import { useSyncExternalStore } from 'react';

import type { StepTestResult, TestStepMode } from '../../lib/api/flows';

export const MAX_ATTEMPTS = 20;

export interface Attempt {
  id: number;
  at: number;
  mode: TestStepMode;
  /** The step's params when it was tested: the config half of the Δ view. */
  config: Record<string, unknown>;
  /** Where its input came from, as the Test with selection said. */
  source: string;
  /** The input it was tested on, by port, as the Input pane showed it: what
   *  Save as test case pins on the steps feeding this one. */
  inputs?: Record<string, Array<Record<string, unknown>>>;
  result: StepTestResult;
}

const store = new Map<string, Attempt[]>();
const listeners = new Set<() => void>();
let nextId = 1;

const key = (flowId: string, nodeId: string) => `${flowId}:${nodeId}`;

export function recordAttempt(
  flowId: string,
  nodeId: string,
  attempt: Omit<Attempt, 'id' | 'at'>,
): Attempt {
  const entry: Attempt = { ...attempt, id: nextId++, at: Date.now() };
  const list = [entry, ...(store.get(key(flowId, nodeId)) ?? [])].slice(0, MAX_ATTEMPTS);
  store.set(key(flowId, nodeId), list);
  for (const listener of listeners) listener();
  return entry;
}

export function attemptsFor(flowId: string, nodeId: string): Attempt[] {
  return store.get(key(flowId, nodeId)) ?? EMPTY;
}

const EMPTY: Attempt[] = [];

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useAttempts(flowId: string | undefined, nodeId: string): Attempt[] {
  return useSyncExternalStore(subscribe, () => (flowId ? attemptsFor(flowId, nodeId) : EMPTY));
}

/** Test-only: forget every attempt. */
export function clearAttempts(): void {
  store.clear();
  for (const listener of listeners) listener();
}

let revision = 0;
listeners.add(() => {
  revision += 1;
});

/** Re-render when any step's attempts change (8.4 build progress). */
export function useAttemptsRevision(): number {
  return useSyncExternalStore(subscribe, () => revision);
}
