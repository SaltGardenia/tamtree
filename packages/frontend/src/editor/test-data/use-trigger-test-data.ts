/**
 * Step Workbench: the trigger's test data has one home — the **Test with**
 * selection — and it is read-only in the editor (evals-only test data): test
 * cases and their data are created and edited on the Evals page.
 *
 * - **A case is picked** (test case mode): its trigger items, and a link to edit
 *   the case in Evals. A case in this flow's own tests is also editable in the
 *   panel (manual-trigger-panel A).
 * - **A past run is being edited with**: its recorded trigger output.
 * - **Nothing is picked**: no data. A case named "Default" is not a fallback;
 *   it is an ordinary case, used only when picked.
 */
import { useQuery } from '@tanstack/react-query';

import { type FlowCase, flowSuitesKey, getFlowSuites } from '../../lib/api/evals';
import { getNodeOutput } from '../../lib/api/flows';
import type { PinnedItem } from '../types';
import { useTestWith } from './use-test-with';

export type TriggerTestDataKind = 'case' | 'run' | 'none';

export interface TriggerTestData {
  /** Where the data shown comes from. */
  kind: TriggerTestDataKind;
  /** The case's name, when `kind` is `case`. */
  caseName?: string;
  /** The past run, when `kind` is `run`. */
  runId?: string;
  items: PinnedItem[];
  /** False while a selected case or run is still loading. */
  ready: boolean;
  /** The Evals page for the picked case, or for the flow's tests. */
  editHref?: string;
  /** The picked case itself, when `kind` is `case`. */
  testCase?: FlowCase;
  /** True when the picked case is in this flow's own tests, so the panel may
   *  edit it (manual-trigger-panel A). A case from another flow's tests — a
   *  gate suite — is edited there. */
  ownCase: boolean;
}

export function useTriggerTestData(
  flowId: string | undefined,
  triggerId: string | undefined,
): TriggerTestData {
  const { selection } = useTestWith();
  const suites = useQuery({
    queryKey: flowSuitesKey(flowId ?? ''),
    queryFn: () => getFlowSuites(flowId!),
    enabled: Boolean(flowId),
  });
  const own = suites.data?.own;

  let testCase: FlowCase | undefined;
  if (selection.kind === 'case') {
    testCase =
      own?.cases.find((candidate) => candidate.id === selection.caseId) ??
      (suites.data?.gates ?? [])
        .flatMap((suite) => suite.cases)
        .find((candidate) => candidate.id === selection.caseId);
  }
  const runId = selection.kind === 'run' ? selection.runId : undefined;
  const runOutput = useQuery({
    queryKey: ['node-output', runId, triggerId],
    queryFn: () => getNodeOutput(runId!, triggerId!),
    enabled: Boolean(runId && triggerId),
    retry: false,
  });

  const items: PinnedItem[] =
    selection.kind === 'case'
      ? ((testCase?.fixture?.trigger?.items ?? []) as unknown as PinnedItem[])
      : selection.kind === 'run'
        ? ((runOutput.data?.ports?.['main'] ?? []) as unknown as PinnedItem[])
        : [];
  const editHref = testCase
    ? `/evals/${testCase.suite_id}?case=${testCase.id}`
    : selection.kind === 'none' && own
      ? `/evals/${own.suite.id}`
      : undefined;

  return {
    kind: selection.kind,
    caseName: testCase?.name,
    runId,
    items,
    ready: selection.kind === 'run' ? !runOutput.isLoading : !suites.isLoading,
    editHref,
    testCase,
    ownCase: Boolean(testCase && own?.cases.some((candidate) => candidate.id === testCase.id)),
  };
}
