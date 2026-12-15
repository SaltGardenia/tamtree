/**
 * Where a branching step's items actually went.
 *
 * This is the task's acceptance test, and the reason is that an If step was the
 * emptiest panel in the editor: one condition field, and nothing else at all.
 * Everything a person wants to know about an If — *did anything take the true
 * branch?* — was only answerable by opening the run drawer and reading the
 * tree, on a step whose entire purpose is that split.
 *
 * So the card names every branch the manifest declares, in port order, and
 * after a run says how many items each received. Two details that are the
 * whole value:
 *
 * - **Every declared port, always** — including the ones that got nothing. `0`
 *   is the answer people are looking for ("why did nothing send?"), and a
 *   card listing only non-empty ports answers a different question by
 *   omitting it. The run's own port map omits empty ports (`IfNode.execute`
 *   filters them), so this cannot be built from the response alone.
 * - **"Not run yet" is said once, at the card**, rather than as a dash on
 *   every row. No run and a run where everything went one way are different
 *   facts and must not look alike.
 */

import { useQuery } from '@tanstack/react-query';
import { Shuffle } from 'lucide-react';

import { getNodeOutput } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import type { PortSpec } from '../types';
import { CompactEmpty, StepCard } from './StepCard';

export interface BranchesCardProps {
  title: string;
  nodeId: string;
  /** The manifest's declared outputs, in port order. */
  outputs: PortSpec[];
  /** The run to read counts from. Without one the card says so. */
  runId?: string;
}

export function BranchesCard({ title, nodeId, outputs, runId }: BranchesCardProps) {
  /* The same query key the Input card uses, so a step's output is fetched once
     per run and shared however many surfaces ask for it. */
  const output = useQuery({
    queryKey: ['node-output', runId, nodeId],
    queryFn: () => getNodeOutput(runId!, nodeId),
    enabled: Boolean(runId),
  });

  const ports = output.data?.ports;
  const total = ports ? Object.values(ports).reduce((sum, items) => sum + items.length, 0) : 0;

  if (outputs.length === 0) return null;

  return (
    <StepCard
      title={title}
      icon={Shuffle}
      accessory={
        ports ? (
          <span className="rounded-full bg-surface-2 px-2 py-0.5 text-xs tabular-nums text-ink-2">
            {`${total} item${total === 1 ? '' : 's'}`}
          </span>
        ) : undefined
      }
    >
      {/* The branches are named whether or not there is a run. Which branches
          this step *has* is a fact about the step, and hiding the list behind
          an empty state would mean the card said nothing at all about an If
          nobody has run — which is the panel this task exists to fix. */}
      <ul className="divide-y divide-line overflow-hidden rounded-btn border border-line">
        {outputs.map((port) => {
          // A declared port missing from the response received nothing — the
          // engine drops empty ports, so "absent" is "zero" for a port that was
          // declared, and only for one that was.
          const count = ports ? (ports[port.name]?.length ?? 0) : undefined;
          return (
            <li key={port.name} className="flex items-center gap-2 px-2.5 py-1.5 text-xs">
              <span className="min-w-0 flex-1 truncate font-mono text-ink">{port.name}</span>
              {output.isLoading ? (
                <span className="text-ink-3">…</span>
              ) : count === undefined ? (
                <span className="text-ink-3">—</span>
              ) : (
                <span className={cn('tabular-nums', count === 0 ? 'text-ink-3' : 'text-ink-2')}>
                  {/* One string, not `{count} item{s}`: three text nodes read
                      as three fragments to a screen reader, and cannot be found
                      by the text they visibly say. */}
                  {`${count} item${count === 1 ? '' : 's'}`}
                </span>
              )}
            </li>
          );
        })}
      </ul>

      {(!runId || output.isError) && (
        <CompactEmpty icon={Shuffle}>
          {output.isError
            ? 'Couldn’t load this step’s last run.'
            : 'Run the flow to see how many items take each branch.'}
        </CompactEmpty>
      )}
    </StepCard>
  );
}
