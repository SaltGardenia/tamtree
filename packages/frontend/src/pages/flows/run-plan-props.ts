import type { RunPlanDock } from '../../editor/canvas/EditorSidePanel';
import { compileRows } from '../../editor/run/run-plan-rows';
import type { useRunPanel } from '../../editor/run/use-run-panel';
import { shortRunId } from '../../editor/run/use-editor-run';

/** The canvas's run panel, built from `useRunPanel`'s state: the plan, its
 *  choices and start, then the run's progress and result. `null` while no
 *  panel is open or the draft cannot be run here. Moved out of
 *  `FlowEditorPage`. */
export function runPlanFor(
  panel: ReturnType<typeof useRunPanel>,
  {
    testRunnable,
    readOnlyView,
    lockedOut,
    wholeDraft,
    flowName,
    running,
    cancelTestRun,
    onSaveAsCase,
  }: {
    /** The flow's run control is a test run (not a crew's chat). */
    testRunnable: boolean;
    readOnlyView: boolean;
    lockedOut: boolean;
    /** The run is of the whole draft, not on a past run's data. */
    wholeDraft: boolean;
    flowName?: string;
    running: boolean;
    cancelTestRun: { mutate: (runId: string) => void; isPending: boolean; isSuccess: boolean };
    onSaveAsCase: (runId: string) => void;
  },
): RunPlanDock | null {
  const { runPanel, setRunPanel, setPlanChoices, openRunPanel, panelStart, panelEntry } = panel;
  const { panelSource, panelPlan, panelRows, panelGate, panelDataFrom, panelStartOptions } = panel;
  const { panelRun, panelPhase, panelOutcomes, panelErrors, startPanelRun, panelFailure } = panel;
  return (
    runPanel && testRunnable && !readOnlyView && !lockedOut
      ? {
          entry: panelEntry ?? runPanel.entry,
          rows: panelRows,
          loading: panelPlan.isFetching,
          error: panelPlan.error ? 'Couldn’t plan this run — try again.' : null,
          dataFrom: panelDataFrom,
          startNodeId: panelStart,
          wholeDraft,
          startOptions: panelStartOptions,
          /* Start at moves the start; a whole-draft run is Run…, a
             start on a step is Continue (Resume stays Resume). */
          onStartChange: (startNodeId) =>
            setRunPanel(
              (current) =>
                current && {
                  ...current,
                  startNodeId,
                  entry: !startNodeId ? 'run' : current.entry === 'run' ? 'continue' : current.entry,
                },
            ),
          flowName,
          failure: panelFailure,
          gate: panelGate,
          backTo: runPanel.backTo,
          openSignal: runPanel.openSignal,
          running,
          onChoose: (nodeId, source) => setPlanChoices((current) => ({ ...current, [nodeId]: source })),
          onChooseAll: setPlanChoices,
          onClose: () => setRunPanel(null),
          onRun: () => {
            if (!panelRows) return;
            startPanelRun(
              {
                startNodeId: panelStart,
                options: {
                  ...(panelStart ? { scope: 'from' as const } : {}),
                  ...panelSource,
                  ...compileRows(panelRows),
                },
              },
              panelRows,
            );
          },
          /* The rows it ran with, now the run's progress and
             then its result. */
          ...(runPanel.ran
            ? {
                rows: runPanel.ran.rows,
                loading: false,
                error: null,
                dataFrom: runPanel.ran.dataFrom,
              }
            : {}),
          phase: panelPhase,
          outcomes: panelOutcomes,
          errors: panelErrors,
          runStatus: panelRun?.status ?? null,
          onStop: runPanel.ran ? () => cancelTestRun.mutate(runPanel.ran!.runId) : undefined,
          stopping: cancelTestRun.isPending || (cancelTestRun.isSuccess && panelPhase === 'progress'),
          onBackToPlan: () => setRunPanel((current) => current && { ...current, ran: undefined }),
          onRunAgain: runPanel.ran
            ? () => startPanelRun(runPanel.ran!.request, runPanel.ran!.rows)
            : undefined,
          onResumeFrom: (nodeId) => openRunPanel('resume', nodeId),
          /* The result line says which run the reused rows came
             from, and the ended run can be saved as a test case. */
          reusedFrom: runPanel.ran?.request.options.sourceRunId
            ? `run #${shortRunId(runPanel.ran.request.options.sourceRunId)}`
            : undefined,
          onSaveAsCase:
            runPanel.ran && panelPhase === 'result'
              ? () => onSaveAsCase(runPanel.ran!.runId)
              : undefined,
        }
      : null
  );
}
