/**
 * Step Workbench: the flow's data, step by step, for the Test with source on
 * screen — what the Input pane shows and what a trigger's Output shows.
 *
 * The panes used to read only pins and an open run, so a selected test case
 * and every Test step left them empty. This is one answer for "what did step
 * X hand on?", newest evidence first:
 *
 * 1. **This session's tests** on the same source: a Test step returns its own
 *    output and every earlier step's (`upstream_outputs`), kept here.
 * 2. **The selected test case**'s replayed mocks: a step it pins hands on
 *    its pin in the next run, whatever an earlier run produced.
 * 3. **The open run**'s recorded outputs.
 * 4. **The selected test case**: its trigger payload.
 * 5. **Pins** in the draft.
 *
 * Session data lives in memory for the editor session (like attempts),
 * keyed by flow and source so switching Test with never shows another case's
 * values.
 */
import { useQueries, useQuery } from '@tanstack/react-query';
import { createContext, useSyncExternalStore } from 'react';

import { flowSuitesKey, getFlowSuites } from '../../lib/api/evals';
import { getNodeOutput } from '../../lib/api/flows';
import type { PinnedData } from '../types';
import type { TestWithSelection } from '../test-data/use-test-with';

export type Ports = Record<string, Array<{ json: Record<string, unknown> }>>;

export type DataOrigin = 'test' | 'run' | 'case' | 'mock' | 'pin';

export interface StepData {
  ports: Ports;
  origin: DataOrigin;
}

export function sourceKey(selection: TestWithSelection): string {
  if (selection.kind === 'case') return `case:${selection.caseId}`;
  if (selection.kind === 'run') return `run:${selection.runId}`;
  return 'none';
}

const store = new Map<string, Record<string, Ports>>();
const listeners = new Set<() => void>();
let version = 0;

const storeKey = (flowId: string, source: string) => `${flowId}|${source}`;

/** Keep what a Test step saw: its own output and every earlier step's. */
export function recordStepData(flowId: string, source: string, outputs: Record<string, Ports>): void {
  const key = storeKey(flowId, source);
  store.set(key, { ...(store.get(key) ?? {}), ...outputs });
  version += 1;
  listeners.forEach((listener) => listener());
}

export function clearStepData(): void {
  store.clear();
  version += 1;
  listeners.forEach((listener) => listener());
}

/** Forget this session's tests of a flow, on every source: a run started
 *  after them is newer evidence, and session data would otherwise outrank it. */
export function forgetStepData(flowId: string): void {
  const prefix = `${flowId}|`;
  let changed = false;
  for (const key of [...store.keys()]) {
    if (key.startsWith(prefix)) changed = store.delete(key) || changed;
  }
  if (!changed) return;
  version += 1;
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function useSessionData(flowId: string | undefined, source: string): Record<string, Ports> {
  useSyncExternalStore(subscribe, () => version);
  return flowId ? (store.get(storeKey(flowId, source)) ?? {}) : {};
}

export interface FlowDataOptions {
  flowId?: string;
  selection: TestWithSelection;
  runId?: string;
  pinnedData?: PinnedData;
  /** The steps to answer for (the open step's ancestors). */
  stepIds: readonly string[];
  /** The flow's trigger, which a case's payload belongs to. */
  triggerId?: string;
}

/** Every listed step's data, by node id; a step with none is absent. */
export function useFlowData({
  flowId,
  selection,
  runId,
  pinnedData,
  stepIds,
  triggerId,
}: FlowDataOptions): Record<string, StepData> {
  const session = useSessionData(flowId, sourceKey(selection));
  const suites = useQuery({
    queryKey: flowSuitesKey(flowId ?? ''),
    queryFn: () => getFlowSuites(flowId!),
    enabled: Boolean(flowId) && selection.kind === 'case',
  });
  const testCase =
    selection.kind === 'case'
      ? [suites.data?.own, ...(suites.data?.gates ?? [])]
          .flatMap((suite) => suite?.cases ?? [])
          .find((candidate) => candidate.id === selection.caseId)
      : undefined;
  const run = useQueries({
    queries: stepIds.map((id) => ({
      queryKey: ['node-output', runId, id],
      queryFn: () => getNodeOutput(runId!, id),
      enabled: Boolean(runId),
      retry: false,
    })),
  });

  const data: Record<string, StepData> = {};
  stepIds.forEach((id, index) => {
    if (session[id]) {
      data[id] = { ports: session[id], origin: 'test' };
      return;
    }
    const fixture = testCase?.fixture;
    const mock = fixture?.mocks?.[id];
    // Unpinned: the step runs; its recording is not its data.
    if (mock && mock.replay !== false) {
      data[id] = { ports: { [mock.port]: mock.items as Ports['main'] }, origin: 'mock' };
      return;
    }
    const recorded = run[index]?.data?.ports as Ports | undefined;
    if (recorded && Object.keys(recorded).length > 0) {
      data[id] = { ports: recorded, origin: 'run' };
      return;
    }
    const triggerNode = fixture?.trigger?.node ?? triggerId;
    if (fixture?.trigger && id === triggerNode) {
      data[id] = { ports: { main: fixture.trigger.items as Ports['main'] }, origin: 'case' };
      return;
    }
    const pin = pinnedData?.[id];
    if (pin && pin.length > 0) data[id] = { ports: { main: pin as Ports['main'] }, origin: 'pin' };
  });
  return data;
}

/** The selected test case's name, for copy that says what a test runs on. */
export function useCaseName(flowId: string | undefined, selection: TestWithSelection): string | undefined {
  const suites = useQuery({
    queryKey: flowSuitesKey(flowId ?? ''),
    queryFn: () => getFlowSuites(flowId!),
    enabled: Boolean(flowId) && selection.kind === 'case',
  });
  if (selection.kind !== 'case') return undefined;
  return [suites.data?.own, ...(suites.data?.gates ?? [])]
    .flatMap((suite) => suite?.cases ?? [])
    .find((candidate) => candidate.id === selection.caseId)?.name;
}

/** The drawer's flow data, for the step's own surfaces inside it (the Code
 *  catalogue), which otherwise know only the draft's pins. Now a
 *  trigger's test data lives in a test case, never in a pin. Absent outside
 *  the drawer. */
export const FlowDataContext = createContext<Record<string, StepData> | undefined>(undefined);

/** Pins overlaid with the flow data's `main` items: what a step's upstream
 *  handed on, for a reader that takes pins. */
export function pinsWithFlowData(
  pinnedData: PinnedData | undefined,
  flowData: Record<string, StepData> | undefined,
): PinnedData | undefined {
  if (!flowData) return pinnedData;
  const overlay = Object.fromEntries(
    Object.entries(flowData)
      .filter(([, data]) => (data.ports['main']?.length ?? 0) > 0)
      .map(([id, data]) => [id, data.ports['main']]),
  ) as PinnedData;
  return { ...(pinnedData ?? {}), ...overlay };
}

export const ORIGIN_LABEL: Record<DataOrigin, string> = {
  test: 'last test',
  run: 'open run',
  case: 'test data',
  mock: 'mocked',
  pin: 'pinned',
};
