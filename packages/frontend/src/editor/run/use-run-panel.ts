import { useCallback, useEffect, useMemo, useState, type MutableRefObject } from 'react';
import { keepPreviousData, useQuery, type UseQueryResult } from '@tanstack/react-query';

import { getFlowSuites } from '../../lib/api/evals';
import {
  getRun,
  getRunPlan,
  getRunSteps,
  RUN_STEP_PATH_SEP,
  type StudioFlow,
  type TestRunOptions,
} from '../../lib/api/flows';
import type { useTestWith } from '../test-data/use-test-with';
import type { FlowDefinition, NodeManifest } from '../types';
import type { RunProgress } from './run';
import { planRows, rowOutcome, type PlanEntry, type PlanPhase, type PlanRow, type RowChoices } from './run-plan-rows';
import { isRunInFlight, shortRunId, type useEditorRun } from './use-editor-run';

/** A run the panel asks for: where it starts and the options it runs with. */
export interface PanelRunRequest {
  startNodeId?: string;
  options: TestRunOptions;
}

/** What the editor page hands the run panel. */
export interface RunPanelInput {
  flowId: string;
  /** A viewed run or version, or a lost edit lock, shuts the panel. */
  readOnlyView: boolean;
  lockedOut: boolean;
  testWith: ReturnType<typeof useTestWith>['selection'];
  /** The canvas's latest definition, ahead of the fetched one. */
  draft: MutableRefObject<FlowDefinition | null>;
  flowQuery: Pick<UseQueryResult<StudioFlow>, 'data' | 'dataUpdatedAt'>;
  manifests: ReadonlyMap<string, NodeManifest>;
  flowSuites: Pick<UseQueryResult<Awaited<ReturnType<typeof getFlowSuites>>>, 'data'>;
  progress: RunProgress | null;
  editorRun: ReturnType<typeof useEditorRun>;
  pinnedRun: Pick<UseQueryResult<Awaited<ReturnType<typeof getRun>>>, 'data'>;
  /** Start a test run; `onStarted` gets its id. */
  startRun: (request: PanelRunRequest, onStarted: (runId: string) => void) => void;
  /** Clear a failed Stop before the next run. */
  resetCancel: () => void;
}

/** The run panel (Run…, Continue from here, Resume): which start it is on,
 *  the author's picks, the plan the server answers them with, and, once its
 *  Run is pressed, that run's progress and outcomes. Also where Resume would
 *  start, read off a pinned run that failed or was stopped. */
export function useRunPanel({
  flowId,
  readOnlyView,
  lockedOut,
  testWith,
  draft,
  flowQuery,
  manifests,
  flowSuites,
  progress,
  editorRun,
  pinnedRun,
  startRun,
  resetCancel,
}: RunPanelInput) {
  /* Continue from here and Resume open the run
     panel; only its button runs. The picks are this run's, reset whenever the
     panel opens on another start. */
  const [runPanel, setRunPanel] = useState<{
    entry: PlanEntry;
    startNodeId?: string;
    backTo?: string;
    /** Bumped on every open, so the canvas shuts a step drawer opened over it. */
    openSignal: number;
    /** Once its Run is pressed, the run, the rows it ran with and the
     *  request, so the rows can show progress and Run again can repeat it. */
    ran?: {
      runId: string;
      rows: PlanRow[];
      dataFrom: string;
      request: { startNodeId?: string; options: TestRunOptions };
    };
  } | null>(null);
  const [planChoices, setPlanChoices] = useState<RowChoices>({});
  /* The panel plans and runs the draft: switching to a viewed run ("As it
     ran", a version) or losing the edit lock shuts it, as the drawer's other
     draft-only controls go away. It does not come back on the way out. */
  useEffect(() => {
    if (readOnlyView || lockedOut) setRunPanel(null);
  }, [readOnlyView, lockedOut]);
  const openRunPanel = useCallback((entry: PlanEntry, startNodeId?: string, backTo?: string) => {
    setPlanChoices({});
    setRunPanel((current) => ({ entry, startNodeId, backTo, openSignal: (current?.openSignal ?? 0) + 1 }));
  }, []);
  /* With a past run as Data from there is no whole-draft run: running it all
     again from the trigger would only repeat that run.
     Run… then starts on the first step after the trigger, the trigger reused
     from the run, and Start at offers steps only. */
  const panelStart = (() => {
    /* A start the author asked for stays, whatever Data
       from becomes. With no data, a later start is blocked and says so; it is
       never quietly widened to the whole draft. */
    if (runPanel?.startNodeId || testWith.kind !== 'run') return runPanel?.startNodeId;
    const definition = draft.current ?? flowQuery.data?.definition;
    const steps = (definition?.nodes ?? []).filter((node) => manifests.get(node.type)?.kind !== 'trigger');
    const triggers = new Set((definition?.nodes ?? []).map((node) => node.id).filter((nodeId) => !steps.some((node) => node.id === nodeId)));
    const fed = definition?.connections.find((connection) => triggers.has(connection.from_node))?.to_node;
    return fed ?? steps[0]?.id;
  })();
  /* Shown as Continue from that step, though the toolbar's Run… opened it. */
  const panelEntry: PlanEntry | undefined = runPanel
    ? runPanel.entry === 'run' && panelStart
      ? 'continue'
      : !panelStart && testWith.kind === 'none'
        ? 'run'
        : runPanel.entry
    : undefined;
  /* Continue and Resume reuse the run's outputs before the start; with no
     start (a test case or no data) a whole-draft run reuses nothing. */
  const panelSource = {
    ...(testWith.kind === 'case' ? { caseId: testWith.caseId } : {}),
    ...(testWith.kind === 'run' && panelStart ? { sourceRunId: testWith.runId } : {}),
  };
  /* Re-planned with the author's picks only: the defaults are the server's
     answer to those, so planning with them as well would chase its own tail. */
  const panelPlan = useQuery({
    queryKey: [
      'run-panel-plan',
      flowId,
      panelStart ?? null,
      panelSource.caseId ?? null,
      panelSource.sourceRunId ?? null,
      planChoices,
      flowQuery.dataUpdatedAt,
    ],
    queryFn: async () => {
      const explicit = Object.entries(planChoices);
      const options: TestRunOptions = {
        scope: panelStart ? ('from' as const) : ('flow' as const),
        ...panelSource,
        dryRun: true,
        live: explicit.filter(([, source]) => source === 'send').map(([node]) => node),
        rerun: explicit
          .filter(([, source]) => source === 'run' || source === 'send' || source === 'preview')
          .map(([node]) => node),
        stopBefore: explicit.filter(([, source]) => source === 'stop').map(([node]) => node),
      };
      return getRunPlan(flowId, panelStart, options);
    },
    /* Not while its run goes: starting it pins the run, which moves Data from
       to it. Back to plan re-plans on that run, which is what Resume wants. */
    enabled: Boolean(runPanel) && !runPanel?.ran,
    placeholderData: keepPreviousData,
  });
  const panelRows = panelPlan.data ? planRows(panelPlan.data.plan, panelStart, planChoices) : undefined;
  /* This start's gate. A plan kept from the previous
     start while the next one loads must not block it. */
  const panelGate =
    panelStart && panelPlan.data?.blocked?.node_id === panelStart ? panelPlan.data.blocked : null;
  const panelDataFrom =
    testWith.kind === 'run'
      ? `Run #${shortRunId(testWith.runId)}`
      : testWith.kind === 'case'
        ? `Test case “${flowSuites.data?.own?.cases.find((testCase) => testCase.id === testWith.caseId)?.name || '…'}”`
        : 'No data';
  /* Start at: the plan's steps in run order, then any it left out; never
     the trigger, which is the whole-draft choice. A step the plan's gate
     blocks is grayed out with why. */
  const panelStartOptions = (() => {
    const blocked = new Map((panelPlan.data?.starts ?? []).map((gate) => [gate.node_id, gate]));
    const nodes = (draft.current ?? flowQuery.data?.definition)?.nodes ?? [];
    const steps = nodes.filter((node) => manifests.get(node.type)?.kind !== 'trigger');
    const planned = (panelRows ?? []).map((row) => row.step.node_id);
    const ordered = [
      ...planned.filter((nodeId) => steps.some((node) => node.id === nodeId)),
      ...steps.map((node) => node.id).filter((nodeId) => !planned.includes(nodeId)),
    ];
    return ordered.map((nodeId) => ({ id: nodeId, name: nodeId, blocked: blocked.get(nodeId) }));
  })();
  /* The panel's own run, while the stream still describes it. */
  const panelRun =
    runPanel?.ran && progress?.runId === runPanel.ran.runId ? progress : null;
  const panelPhase: PlanPhase = !runPanel?.ran
    ? 'plan'
    : panelRun && isRunInFlight(panelRun.status)
      ? 'progress'
      : 'result';
  const panelOutcomes = runPanel?.ran
    ? Object.fromEntries(
        runPanel.ran.rows.map((row) => [
          row.step.node_id,
          rowOutcome(row.choice, panelRun?.nodes[row.step.node_id], panelPhase === 'result'),
        ]),
      )
    : undefined;
  const panelErrors = panelRun
    ? Object.fromEntries(Object.entries(panelRun.nodes).map(([nodeId, state]) => [nodeId, state.error]))
    : undefined;
  const startPanelRun = (request: { startNodeId?: string; options: TestRunOptions }, rows: PlanRow[]) => {
    const dataFrom = runPanel?.ran?.dataFrom ?? panelDataFrom;
    resetCancel();
    startRun(request, (runId) =>
      setRunPanel((current) => current && { ...current, ran: { runId, rows, dataFrom, request } }),
    );
  };

  /* Resume from <step> — the pinned run failed or was stopped, and this is
     the step it ended at. The live stream says first; a run pinned from
     history says through its step rows (the run drawer's own cache entry). */
  const pinnedStatus = editorRun.live?.status ?? pinnedRun.data?.status ?? null;
  const pinnedEnded = pinnedStatus === 'failed' || pinnedStatus === 'cancelled';
  const pinnedSteps = useQuery({
    queryKey: ['run-steps', editorRun.runId],
    queryFn: () => getRunSteps(editorRun.runId as string),
    enabled: Boolean(editorRun.runId) && pinnedEnded && !editorRun.live,
    staleTime: 5 * 60_000,
  });
  const resumeNodeId = useMemo(() => {
    if (!pinnedEnded) return null;
    const liveFailed = Object.entries(editorRun.live?.nodes ?? {}).find(([, state]) => state.status === 'failed');
    const rows = pinnedSteps.data?.items ?? [];
    const ended = rows.find((step) => step.status === 'failed') ?? rows.find((step) => step.status === 'cancelled');
    const nodeId = liveFailed?.[0] ?? ended?.node_id?.split(RUN_STEP_PATH_SEP)[0] ?? null;
    // A step deleted since the run has nothing to resume from.
    const nodes = (draft.current ?? flowQuery.data?.definition)?.nodes ?? [];
    return nodeId && nodes.some((node) => node.id === nodeId) ? nodeId : null;
  }, [pinnedEnded, editorRun.live, pinnedSteps.data, flowQuery.data]);
  /* The panel's Resume names why its start failed in the run. */
  const panelFailure = (() => {
    if (runPanel?.entry !== 'resume' || !runPanel.startNodeId) return null;
    const nodeId = runPanel.startNodeId;
    const live = editorRun.live?.nodes[nodeId]?.error;
    const recorded = pinnedSteps.data?.items.find(
      (step) => step.node_id?.split(RUN_STEP_PATH_SEP)[0] === nodeId && step.status === 'failed',
    )?.error;
    const error = live ?? (typeof recorded?.message === 'string' ? recorded.message : null);
    return error ? { step: nodeId, error } : null;
  })();

  return {
    runPanel,
    setRunPanel,
    setPlanChoices,
    openRunPanel,
    panelStart,
    panelEntry,
    panelSource,
    panelPlan,
    panelRows,
    panelGate,
    panelDataFrom,
    panelStartOptions,
    panelRun,
    panelPhase,
    panelOutcomes,
    panelErrors,
    startPanelRun,
    pinnedEnded,
    resumeNodeId,
    panelFailure,
  };
}
