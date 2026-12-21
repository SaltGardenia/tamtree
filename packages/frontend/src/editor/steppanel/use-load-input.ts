import { useMutation } from '@tanstack/react-query';
import { type Dispatch, type SetStateAction, useCallback, useEffect, useRef, useState } from 'react';

import { type StepTestResult, testStep } from '../../lib/api/flows';
import type { UpstreamRef } from '../params/upstream-ref';
import type { StepData } from './flow-data';
import type { CarriedInput } from './step-rail';

/** Manifest categories whose steps cost nothing to run in a test: no model
 *  call, no wait, no human. Only these run on their own to fill the Input. */
const SAFE_TO_AUTORUN = new Set(['Triggers', 'Logic', 'Data']);

/** "Run earlier steps": fill the Input pane by test-running the step before
 *  this one, on its own when every missing step is free to run, otherwise on
 *  the author's click. Moved out of `StepWorkbench`. */
export function useLoadInput({
  flowId,
  nodeId,
  source,
  runId,
  direct,
  carried,
  upstreamSteps,
  flowData,
  getDefinition,
  testSource,
  keep,
  setTestError,
}: {
  flowId?: string;
  nodeId: string;
  /** The Test with source's key; a new source may load again. */
  source: string;
  runId?: string;
  direct: UpstreamRef | undefined;
  carried: CarriedInput | undefined;
  upstreamSteps: UpstreamRef[];
  flowData: Record<string, StepData | undefined>;
  getDefinition?: () => unknown;
  testSource: { run_id?: string; case_id?: string } | undefined;
  keep: (result: StepTestResult, ranNode: string) => void;
  setTestError: Dispatch<SetStateAction<string | null>>;
}) {
  // "Run earlier steps": one dry-run Test step of the step before this one,
  // which runs everything it needs first, fills every Input group.
  const loadInput = useMutation({
    mutationFn: () =>
      testStep(flowId!, direct!.id, {
        mode: 'dry_run',
        definition: getDefinition?.() ?? undefined,
        source: testSource,
      }),
    onSuccess: (result) => {
      keep(result, direct!.id);
      setTestError(result.status === 'succeeded' ? null : (result.error ?? 'An earlier step failed'));
    },
    onError: (error: unknown) =>
      setTestError(error instanceof Error ? error.message : 'The earlier steps could not run'),
  });
  // Pending is tracked off the promise, not `loadInput.isPending`: the
  // auto-load below starts from an effect, and StrictMode's dev remount
  // detaches the mutation observer from a mutation already in flight, so
  // `isPending` stayed true forever and "Running the earlier steps…" never
  // cleared, though the data had landed (`onSuccess` is the mutation's own).
  const [loadingInput, setLoadingInput] = useState(false);
  const startLoadInput = useCallback(() => {
    setLoadingInput(true);
    loadInput
      .mutateAsync()
      .catch(() => undefined)
      .finally(() => setLoadingInput(false));
  }, [loadInput]);
  const canLoadInput = Boolean(flowId && direct && !carried);
  // Fill the Input pane on open when the missing steps are free to run: no
  // model calls, no waits, nothing sent (a dry run guards the rest anyway).
  // Anything costlier waits for the author's click.
  const missing = upstreamSteps.filter((step) => !flowData[step.id]);
  // An open run is the data: never run anything over it.
  const autoLoad =
    canLoadInput &&
    !runId &&
    missing.length > 0 &&
    missing.every((step) => SAFE_TO_AUTORUN.has(step.manifest?.category ?? ''));
  const autoLoaded = useRef<string | null>(null);
  useEffect(() => {
    const key = `${nodeId}|${source}`;
    if (!autoLoad || autoLoaded.current === key || loadingInput) return;
    autoLoaded.current = key;
    startLoadInput();
  }, [autoLoad, nodeId, source, loadingInput, startLoadInput]);

  return { loadingInput, startLoadInput, canLoadInput, missing, autoLoad };
}
