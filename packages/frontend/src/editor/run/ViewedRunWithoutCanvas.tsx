/**
 * Run view modes: a viewed run that has no definition to draw.
 *
 * Viewing a run shows it on the definition that ran (`getRunDefinition`). Some
 * runs have no record of that — a pruned published version, a draft run from
 * before snapshots — and drawing the *draft* in its place is exactly the
 * misleading overlay view mode exists to end. So the editor shows what it does
 * know, the run's steps and how long each took, without a canvas, and says
 * why. It never refuses the run (settled 2026-10-23): the results are the
 * run's, and they are unaffected by the missing picture.
 *
 * Also the loading state, so the draft is never drawn while the run's
 * definition is on its way.
 */
import { useQuery } from '@tanstack/react-query';
import { Loader2, Network } from 'lucide-react';
import { Link, useNavigate } from 'react-router';

import { RunStatusBadge } from '../../components/runs/RunStatusBadge';
import { RunTimeline } from '../../components/runs/RunTimeline';
import { humaniseNodeId } from '../../components/runs/runtree/run-tree';
import { buttonClass, EmptyState } from '../../components/ui';
import { getRun, getRunSteps } from '../../lib/api/flows';
import { formatDuration, runDurationMs } from '../../lib/ui/format';

export function ViewedRunWithoutCanvas({ runId, loading }: { runId: string; loading: boolean }) {
  const navigate = useNavigate();
  // The same keys the chip and the run page use: no extra round trip.
  const run = useQuery({ queryKey: ['run', runId], queryFn: () => getRun(runId), staleTime: 5 * 60_000 });
  const steps = useQuery({
    queryKey: ['run-steps', runId],
    queryFn: () => getRunSteps(runId),
    enabled: !loading,
  });

  if (loading) {
    return (
      <div className="grid h-full place-items-center bg-nested" role="status">
        <span className="inline-flex items-center gap-2 text-sm text-ink-3">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          Loading the workflow this run used…
        </span>
      </div>
    );
  }

  const detailsTo = `/runs/${runId}`;
  return (
    <div className="h-full overflow-y-auto bg-nested p-4">
      <div className="mx-auto flex max-w-3xl flex-col gap-4">
        <EmptyState
          variant="results"
          icon={Network}
          title="This run can’t be drawn"
          detail="The workflow it ran is no longer kept, so there is no canvas to show it on. Its results are below."
          action={
            <Link to={detailsTo} className={buttonClass({ variant: 'secondary', size: 'sm' })}>
              Open run details
            </Link>
          }
        />
        <div className="overflow-hidden rounded border border-line bg-surface">
          <div className="flex items-center gap-2 border-b border-line px-4 py-2">
            <span className="text-sm font-semibold text-ink">Steps</span>
            {run.data && <RunStatusBadge status={run.data.status} dense />}
          </div>
          {steps.data ? (
            <RunTimeline
              steps={steps.data.items}
              label={(step) => (step.node_id ? humaniseNodeId(step.node_id) : step.node_type)}
              totalLabel={run.data ? formatDuration(runDurationMs(run.data)) : undefined}
              selectedNodeId={null}
              // Each step's input and output are on the run page.
              onSelect={() => navigate(detailsTo)}
            />
          ) : (
            <p className="px-4 py-3 text-sm text-ink-3">
              {steps.isError ? 'Couldn’t load this run’s steps.' : 'Loading steps…'}
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
