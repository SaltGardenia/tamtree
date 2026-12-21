import { useEffect, useState } from 'react';

import type { FixtureMock, FlowCase } from '../../lib/api/evals';
import type { RunChange } from '../publish/staleness';
import type { TestWithSelection } from '../test-data/use-test-with';
import { useAttempts } from './attempts';
import type { StepData } from './flow-data';
import { attemptOutput, caseOutput, triggerOutput, useStepOutput } from './WorkbenchOutputPane';

/** What the Output pane shows: the newest of the step's attempts, the open
 *  run's output, a trigger's own test data and the picked case's pin, and
 *  whether the run shown is stale. Moved out of `StepWorkbench`. */
export function useWorkbenchOutput({
  flowId,
  nodeId,
  runId,
  isTrigger,
  flowData,
  selection,
  caseMock,
  caseMockCase,
  changedSinceRun,
  inputStale,
  runChange,
  paramDefaults,
  onRestoreConfig,
}: {
  flowId?: string;
  nodeId: string;
  runId?: string;
  isTrigger: boolean;
  flowData: Record<string, StepData | undefined>;
  selection: TestWithSelection;
  caseMock: FixtureMock | undefined;
  caseMockCase: FlowCase | undefined;
  changedSinceRun: boolean;
  inputStale: boolean;
  runChange: RunChange | null;
  paramDefaults?: Record<string, unknown>;
  onRestoreConfig?: (params: Record<string, unknown>) => void;
}) {
  const runOutput = useStepOutput(runId, nodeId);
  const attempts = useAttempts(flowId, nodeId);
  const [attemptIndex, setAttemptIndex] = useState(0);
  /* The newest evidence is the one to look at: a new attempt, or a run that
     finished after the latest attempt (Continue from here kept showing an
     older Test step). -1 shows the run. */
  const latestAttemptAt = attempts[0]?.at ?? 0;
  /* A step the picked case replays shows its pin (Pin again › Old output kept
     showing the run's value): pinning, or opening the step pinned, is newer
     than every attempt before it. A run doesn't outrank the pin. */
  const pinReplayed = Boolean(caseMock) && caseMock?.replay !== false;
  const [pinnedAt, setPinnedAt] = useState<number | null>(null);
  useEffect(() => setPinnedAt(pinReplayed ? Date.now() : null), [pinReplayed]);
  const pinNewer = pinnedAt != null && latestAttemptAt < pinnedAt;
  const runNewer =
    !pinReplayed && Boolean(runId) && runOutput.finishedAt != null && latestAttemptAt < runOutput.finishedAt;
  useEffect(() => setAttemptIndex(runNewer || pinNewer ? -1 : 0), [attempts.length, runNewer, pinNewer]);
  const shown = attemptIndex >= 0 ? attempts[attemptIndex] : undefined;
  const triggerData = isTrigger ? flowData[nodeId] : undefined;
  /* The run's output
     is what this pane falls back to (no attempt shown), but the step — or one
     before it — changed since that run. Shown, dimmed and labelled, with
     exactly what changed: withholding it hid the very data a resume feeds
     downstream. Until the run's definition loads, the fields are unknown. */
  const staleRun: RunChange | null =
    !shown && !pinReplayed && runId && (changedSinceRun || inputStale)
      ? (runChange ?? { runId, fields: [], feeding: [] })
      : null;
  /* With a case picked and no attempt on screen, the step's
     pin is its output — replayed (even with a run open), or, unpinned and no
     run open, only recorded. */
  const casePinned =
    !shown && caseMock && (pinReplayed || !runId)
      ? caseOutput(caseMock, caseMockCase?.name || 'the test case')
      : null;
  const output = shown
    ? attemptOutput(shown, attemptIndex, attempts.length)
    : !runId && triggerData
      ? triggerOutput(triggerData, selection.kind === 'run' ? selection.runId : undefined)
      : (casePinned ?? runOutput);
  const hasOutput = Boolean(runId) || Boolean(shown) || Boolean(triggerData) || Boolean(casePinned);
  // An unpinned case's recording, for Compare.
  const recording =
    caseMock?.replay === false && caseMock.recorded
      ? {
          caseName: caseMockCase?.name || 'the test case',
          ports: { [caseMock.port]: caseMock.items },
          config: caseMock.recorded.params,
          defaults: paramDefaults ?? {},
        }
      : null;
  // The attempt on screen, the one before it, and the way between them.
  const attempt = shown
    ? {
        current: shown,
        previous: attempts[attemptIndex + 1],
        onRestore: onRestoreConfig ? () => onRestoreConfig(shown.config) : undefined,
        index: attemptIndex,
        total: attempts.length,
        onOlder: () => setAttemptIndex(Math.min(attemptIndex + 1, attempts.length - 1)),
        onNewer: () => setAttemptIndex(Math.max(attemptIndex - 1, 0)),
      }
    : null;
  return { attempts, shown, staleRun, output, hasOutput, recording, attempt };
}
