/**
 * One chat turn's run, opened in place on the conversation page. Before
 * this, the only way into a turn was a grey `Open run →` that left the
 * conversation for `/runs/:id`, so comparing what a turn did with what was
 * said around it meant two tabs. The pane is the run page's own step pane
 * (`CrewRunBody`), listing this turn's steps alone (`turns="own"`): the
 * conversation is already the page around it. The turn's foot carries "Open
 * full page" on to `/runs/:id` while this is open, for the map, the timing
 * view and the run's record.
 *
 * Its trace and step rows are read under the run page's keys
 * (`['run-events', id]`, `['run-steps', id]`), so opening the full page after
 * this costs no second fetch, and the facts strip's read of the trace is the
 * same one.
 */

import { useQuery } from '@tanstack/react-query';

import { Skeleton } from '../ui/skeleton';
import { isConversationRun } from './AgentTracePanel';
import { CrewRunBody } from './CrewRunBody';
import { WORKSPACE_RESTING_H } from './runtree/workspace-layout';
import { isRunInFlight } from '../../editor/run/use-editor-run';
import { getRunEvents, getRunSteps, type StudioRun } from '../../lib/api/flows';

const POLL_MS = 3_000;

export function TurnRunPane({ run }: { run: StudioRun }) {
  const moving = isRunInFlight(run.status);
  const events = useQuery({
    queryKey: ['run-events', run.id],
    queryFn: () => getRunEvents(run.id),
    refetchInterval: moving ? POLL_MS : false,
  });
  const steps = useQuery({
    queryKey: ['run-steps', run.id],
    queryFn: () => getRunSteps(run.id),
    refetchInterval: moving ? POLL_MS : false,
  });
  const trace = events.data?.items;
  const rows = steps.data?.items ?? [];
  const loading = events.isLoading || steps.isLoading;
  // A chat turn of a workflow (not a crew) has steps rather than a
  // conversation; the run page draws those on its map, which this pane has no
  // room for.
  const conversation = !loading && isConversationRun(rows, trace ?? []);

  return (
    <div className="flex flex-col overflow-hidden rounded border border-line bg-surface">
      {loading ? (
        <div className="flex flex-col gap-2 p-4" aria-label="Loading this turn’s steps">
          <Skeleton className="h-4 w-1/3" />
          <Skeleton className="h-4 w-2/3" />
          <Skeleton className="h-4 w-1/2" />
        </div>
      ) : conversation ? (
        <div style={{ height: WORKSPACE_RESTING_H }}>
          <CrewRunBody
            key={run.id}
            runId={run.id}
            conversationId={run.conversation_id ?? null}
            turns="own"
            events={trace}
            loading={false}
            runStatus={run.status}
            steps={rows}
          />
        </div>
      ) : (
        <p className="p-4 text-sm text-ink-3">
          This turn ran as workflow steps, which its run page draws on the workflow’s map. Open the
          full page to see them.
        </p>
      )}
    </div>
  );
}
