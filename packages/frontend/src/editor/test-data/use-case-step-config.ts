/**
 * Which steps the picked test case keeps its own
 * settings for. Read-only in the editor (evals-only test data): the case's
 * settings are edited on the Evals page (`CaseStepSettings`), and the step
 * panel only says that a step's test runs with them.
 */

import { useQuery } from '@tanstack/react-query';

import { type FlowCase, flowSuitesKey, getFlowSuites } from '../../lib/api/evals';
import { replayedRecord } from './case-pins';
import { useTestWith } from './use-test-with';

export interface CaseStepConfig {
  /** The picked case, when it is one of this flow's own (null: none picked). */
  testCase: FlowCase | null;
  /** Whether the picked case keeps its own settings for `step`. */
  keeps: (step: string) => boolean;
  /** The settings that made `step`'s pinned output, while the
   *  picked case replays it (null: not pinned, unpinned, or no record). */
  pinRecord: (step: string) => Record<string, unknown> | null;
}

/** Which case Test with has loaded: the picked one, or none. */
export function loadedCase(
  cases: FlowCase[],
  selection: ReturnType<typeof useTestWith>['selection'],
): FlowCase | null {
  if (selection.kind === 'case') return cases.find((c) => c.id === selection.caseId) ?? null;
  return null;
}

export function useCaseStepConfig(flowId: string | undefined, enabled: boolean): CaseStepConfig {
  const { selection } = useTestWith();
  const suites = useQuery({
    queryKey: flowSuitesKey(flowId ?? ''),
    queryFn: () => getFlowSuites(flowId as string),
    enabled: Boolean(flowId) && enabled,
  });
  const found = enabled ? loadedCase(suites.data?.own?.cases ?? [], selection) : null;
  const testCase = found?.fixture ? found : null;
  const overrides = testCase?.fixture?.overrides ?? {};
  return {
    testCase,
    // A step unpinned from its recording runs with the draft's settings, so
    // its kept ones no longer apply.
    keeps: (step) => {
      const mock = testCase?.fixture?.mocks?.[step];
      if (mock?.replay === false && mock.recorded) return false;
      return Object.keys(overrides[step] ?? {}).length > 0;
    },
    pinRecord: (step) => replayedRecord(testCase?.fixture?.mocks?.[step]),
  };
}
