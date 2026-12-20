import { type Dispatch, type MutableRefObject, type SetStateAction } from 'react';
import { useMutation, useQueryClient, type UseQueryResult } from '@tanstack/react-query';

import { newRunProgress, type RunProgress } from '../../editor/run/run';
import { isRunInFlight, type useEditorRun } from '../../editor/run/use-editor-run';
import { forgetStepData } from '../../editor/steppanel/flow-data';
import { testRunInput, triggerFixture } from '../../editor/test-data/test-data';
import type { useTestWith } from '../../editor/test-data/use-test-with';
import type { FlowDefinition, NodeManifest, PinnedItem } from '../../editor/types';
import {
  cancelRun,
  getNodeOutput,
  getRun,
  startTestRun,
  updateFlow,
  type StudioFlow,
  type TestRunOptions,
} from '../../lib/api/flows';

/** What the editor page hands its test run. */
export interface TestRunInput {
  flowId: string;
  /** The Test with selection, read when the run starts. */
  testWithRef: MutableRefObject<ReturnType<typeof useTestWith>['selection']>;
  /** The canvas's latest definition, saved before the run. */
  draft: MutableRefObject<FlowDefinition | null>;
  flowQuery: Pick<UseQueryResult<StudioFlow>, 'data'>;
  editorDefinition: FlowDefinition | null;
  manifests: Map<string, NodeManifest>;
  baseFor: () => { base_revision_id?: string | null };
  adoptBase: (flow: StudioFlow) => void;
  markPersisted: (sent: FlowDefinition | null) => void;
  progress: RunProgress | null;
  setProgress: Dispatch<SetStateAction<RunProgress | null>>;
  setActiveRunId: Dispatch<SetStateAction<string | null>>;
  editorRun: ReturnType<typeof useEditorRun>;
  pinnedRun: Pick<UseQueryResult<Awaited<ReturnType<typeof getRun>>>, 'data'>;
  setRefusal: Dispatch<SetStateAction<unknown>>;
  onWriteError: (error: unknown) => void;
}

/** The editor's test run: saving the draft and starting a run of it with the
 *  Test with selection's data, and stopping a run, with the Stop button's
 *  acknowledgement held until the run actually winds down. */
export function useTestRun({
  flowId,
  testWithRef,
  draft,
  flowQuery,
  editorDefinition,
  manifests,
  baseFor,
  adoptBase,
  markPersisted,
  progress,
  setProgress,
  setActiveRunId,
  editorRun,
  pinnedRun,
  setRefusal,
  onWriteError,
}: TestRunInput) {
  const queryClient = useQueryClient();

  const run = useMutation({
    mutationFn: async (target?: string | { startNodeId?: string; options: TestRunOptions }) => {
      const startNodeId = typeof target === 'string' ? target : target?.startNodeId;
      let runOptions = typeof target === 'object' ? target.options : undefined;
      // The run starts from the Test with selection: a picked case (test case
      // mode) brings its trigger items and its mocks; a past run being edited
      // brings its recorded trigger payload. Nothing picked is a run with no
      // test data — test data lives in test cases, managed on the Evals page
      // (evals-only test data, which retired the Default-case fallback).
      const selection = testWithRef.current;
      if (!runOptions?.caseId && !runOptions?.sourceRunId && selection.kind === 'case') {
        runOptions = { ...(runOptions ?? {}), caseId: selection.caseId };
      }
      const explicitCase = Boolean(runOptions?.caseId);
      /* What sends is in the request, from the run
         panel's rows; every other side-effecting step dry-runs. */
      runOptions = { dryRun: true, ...(runOptions ?? {}) };
      // Test the draft as it stands: persist the canvas state first. A
      // test-run of a code-managed flow overrides the guard (the banner is shown).
      const definitionAtRun = draft.current;
      if (definitionAtRun) {
        adoptBase(
          await updateFlow(flowId, {
            definition: definitionAtRun,
            override_managed: flowQuery.data?.managed_by === 'code',
            ...baseFor(),
          }),
        );
      }
      /* A past run's payload travels as the request's `input` — the same
         channel the API, the CLI, the webhook ingress and the poller already
         use — so a test run and a real one reach the first step by one path. */
      const fixture = triggerFixture(definitionAtRun ?? editorDefinition, manifests);
      // A test case brings its own trigger items (4.1). A chosen run's payload
      // is its trigger's recorded output. Otherwise it is the trigger's typed
      // values, when it has any.
      let input: Record<string, unknown> | undefined;
      if (!explicitCase && selection.kind === 'run' && !runOptions?.sourceRunId && fixture) {
        const recorded = await queryClient
          .fetchQuery({
            queryKey: ['node-output', selection.runId, fixture.nodeId],
            queryFn: () => getNodeOutput(selection.runId, fixture.nodeId),
            retry: false,
          })
          .catch(() => undefined);
        input = testRunInput(recorded?.ports?.['main'] as PinnedItem[] | undefined);
      } else if (!explicitCase && selection.kind === 'none' && !runOptions?.sourceRunId) {
        // Nothing picked: the values typed on the trigger's panel, its pin.
        // A whole-flow run never precompletes a
        // trigger from its pin, so they travel as the request's input.
        input = testRunInput(fixture?.items);
      }
      const started = await startTestRun(flowId, startNodeId, input, runOptions);
      return { started, definitionAtRun };
    },
    onSuccess: ({ started, definitionAtRun }) => {
      // `draft.current` is only populated once the canvas has emitted a
      // change, so a run started on a freshly loaded flow would otherwise
      // report "0 steps" and leave the progress bar meaningless.
      const steps = (draft.current ?? flowQuery.data?.definition)?.nodes.length ?? 0;
      markPersisted(definitionAtRun);
      // The Input pane reads this run from here on, not what an earlier Test
      // step saw (Continue from here kept showing the old upstream values).
      forgetStepData(flowId);
      setProgress(newRunProgress(started.id, steps));
      setActiveRunId(started.id);
      /* Pressing Run is the user saying which execution they mean, so it
         writes `?run=`. `replace`, because Run is an action rather than
         navigation — Back should return to wherever the reader came from, not
         to the same editor one run ago. This is the *only* place a started run
         reaches the URL: the stream's terminal event, every poll and every
         invalidate deliberately leave it alone (see `use-editor-run.ts`).
         In edit mode: the run is of the draft on screen, which the person was
         just editing and will most likely keep editing (run view modes). */
      editorRun.pin(started.id, { replace: true, mode: 'edit' });
    },
  });

  /* The canvas's own Stop, for the test run it just started — same endpoint
     the run detail page uses. The stream carries the eventual `cancelled`
     status back through `applyRunEvent`; this call only requests it.

     Two ways that read as broken are fixed here. The button labelled itself from
     `isPending` alone, so the moment the POST returned — long before the
     worker actually wound the run down — it flipped from "Stopping…" back to
     "Stop", as though the click had been dropped. It now stays acknowledged
     until the run reaches a terminal state, which is the thing the person
     asked for and the only honest end of the interaction. And a *failed*
     cancel used to be silent; it now says so, through the same refusal banner
     save and publish use. */
  const cancelTestRun = useMutation({
    /* (Bucket 1): the run id is a parameter, not a fixed target. Stop used
       to be wired to `progress.runId` — this session's own run — so a run a
       schedule or a teammate started could be pinned, watched and painted onto
       the canvas with no way to stop it, though `POST /api/runs/{id}/cancel`
       is at the `_EDITOR` rung like everything else the editor does. Passing
       the id rather than widening what the mutation points at is what keeps
       `onStopAndRun` aimed at the session run, which is the run its banner is
       about. */
    mutationFn: (runId: string) => cancelRun(runId),
    onSuccess: () => setRefusal(null),
    onError: onWriteError,
  });
  /* The acknowledgement outlives the request: a cancel returns long before the
     worker winds the run down, and a button that flips back to "Stop" in that
     gap reads as a dropped click. Keyed on the *pinned* run's status rather
     than this session's, since that is now what the button may be stopping —
     and on `isRunInFlight`, so a run that parks on a gate mid-cancel is still
     counted as not yet stopped. */
  const stoppableRunId = editorRun.runId ?? progress?.runId ?? null;
  const stoppableStatus = editorRun.live?.status ?? pinnedRun.data?.status ?? null;
  const stopping =
    cancelTestRun.isPending || (cancelTestRun.isSuccess && isRunInFlight(stoppableStatus));

  return { run, cancelTestRun, stoppableRunId, stoppableStatus, stopping };
}
