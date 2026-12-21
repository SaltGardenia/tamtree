import { useMutation } from '@tanstack/react-query';
import { type Dispatch, type SetStateAction, useState } from 'react';

import { type StepTestResult, type TestStepMode, testStep } from '../../lib/api/flows';
import type { TestWithSelection } from '../test-data/use-test-with';
import { recordAttempt } from './attempts';
import { recordStepData } from './flow-data';
import type { CarriedInput } from './step-rail';
import type { PaneLayout } from './workbench-layout';

/** The Test with source, as a Test step's request names it and as its
 *  attempt and the Output pane say it. */
export function testWithSource(selection: TestWithSelection, caseName: string | undefined) {
  return selection.kind === 'case'
    ? {
        label: `"${caseName ?? 'the selected case'}"`,
        request: { case_id: selection.caseId },
        attempt: `case ${selection.caseId}`,
      }
    : selection.kind === 'run'
      ? {
          label: `the data of run #${selection.runId.slice(-6)}`,
          request: { run_id: selection.runId },
          attempt: `run #${selection.runId.slice(-6)}`,
        }
      : { label: 'pinned data', request: undefined, attempt: 'pins' };
}

/** Test step: run this one step, keep what it and the steps before it
 *  returned as the source's data, record the attempt and open Output.
 *  Moved out of `StepWorkbench`. */
export function useTestStep({
  flowId,
  nodeId,
  source,
  testSource,
  attemptSource,
  carried,
  getDefinition,
  params,
  testedInputs,
  setLayout,
}: {
  flowId?: string;
  nodeId: string;
  /** The Test with source's key, where the step data is kept. */
  source: string;
  testSource: { run_id?: string; case_id?: string } | undefined;
  /** How the attempt names the source. */
  attemptSource: string;
  carried: CarriedInput | undefined;
  getDefinition?: () => unknown;
  params?: Record<string, unknown>;
  testedInputs: Record<string, Array<Record<string, unknown>>> | undefined;
  setLayout: Dispatch<SetStateAction<PaneLayout>>;
}) {
  /* Whether Test step sends this step for real — its own
     choice on its button, never a flow setting. Preview until picked. */
  const [testSends, setTestSends] = useState(false);
  const [testError, setTestError] = useState<string | null>(null);

  const keep = (result: StepTestResult, ranNode: string) => {
    if (!flowId) return;
    recordStepData(flowId, source, {
      ...(result.upstream_outputs ?? {}),
      ...(result.status === 'succeeded' ? { [ranNode]: result.ports } : {}),
    });
  };

  const test = useMutation({
    mutationFn: (mode: TestStepMode) =>
      testStep(flowId!, nodeId, {
        // The step sends only when Send is its choice, which travels as
        // `live`; the mode only says whether to use the pin.
        mode: mode === 'pinned' ? 'pinned' : 'dry_run',
        live: testSends && mode !== 'pinned' ? [nodeId] : [],
        ...(carried ? { inputs: { main: carried.items } } : {}),
        definition: getDefinition?.() ?? undefined,
        source: testSource,
      }),
    onSuccess: (result, mode) => {
      setTestError(null);
      keep(result, nodeId);
      recordAttempt(flowId!, nodeId, {
        mode,
        config: { ...(params ?? {}) },
        source: attemptSource,
        inputs: testedInputs,
        result,
      });
      setLayout((current) => (current.output ? current : { ...current, output: true }));
    },
    onError: (error: unknown) =>
      setTestError(error instanceof Error ? error.message : 'The test could not start'),
  });

  return { test, keep, testSends, setTestSends, testError, setTestError };
}
