/**
 * What is wired into each of a Merge step's inputs, and how much of it
 * arrived.
 *
 * A Merge has two inputs and one param ("how"), so its panel said almost
 * nothing about the thing that actually goes wrong with a merge: which branch
 * is on `main`, which is on `secondary`, and whether either of them sent
 * anything. That is on the canvas, in two edges you have to trace by eye, and
 * it is the first question asked when a merge produces half what was expected.
 *
 * The sources come from the canvas — the panel has no edges of its own, and
 * deriving them here from `upstreamSteps` would be a guess, because that list
 * is every ancestor with the port information already thrown away.
 */

import { useQueries } from '@tanstack/react-query';
import { Inbox, Unplug } from 'lucide-react';

import { getNodeOutput } from '../../lib/api/flows';
import type { PinnedData, PortSpec } from '../types';
import { CompactEmpty, StepCard } from './StepCard';

/** One inbound edge, as the canvas sees it. */
export interface InboundSource {
  /** The input port this edge lands on (`main`, `secondary`). */
  port: string;
  /** The step it comes from. */
  from: string;
}

export interface MergeInputsCardProps {
  title: string;
  /** The manifest's declared inputs, in port order — so an unwired port is
   *  still a row, which is the row people are looking for. */
  inputs: PortSpec[];
  sources: InboundSource[];
  runId?: string;
  pinnedData?: PinnedData;
}

export function MergeInputsCard({
  title,
  inputs,
  sources,
  runId,
  pinnedData,
}: MergeInputsCardProps) {
  const wired = inputs.map((port) => ({
    port: port.name,
    from: sources.find((source) => source.port === port.name)?.from,
  }));

  /* One query per wired source, on the shared `node-output` key. Pinned data
     wins where it exists, for the reason the Input card gives: it is what the
     next run will actually use. */
  const queries = useQueries({
    queries: wired.map((row) => ({
      queryKey: ['node-output', runId, row.from],
      queryFn: () => getNodeOutput(runId!, row.from!),
      enabled: Boolean(runId) && Boolean(row.from) && !(pinnedData?.[row.from!]?.length ?? 0),
    })),
  });

  if (inputs.length === 0) return null;

  return (
    <StepCard title={title} icon={Inbox}>
      <ul className="divide-y divide-line overflow-hidden rounded-btn border border-line">
        {wired.map((row, index) => {
          const pinned = row.from ? pinnedData?.[row.from] : undefined;
          const count = pinned?.length ?? queries[index]?.data?.ports.main?.length;
          return (
            <li key={row.port} className="flex items-center gap-2 px-2.5 py-1.5 text-xs">
              <span className="shrink-0 font-mono text-ink-3">{row.port}</span>
              {row.from ? (
                <>
                  <span className="min-w-0 flex-1 truncate text-ink">{row.from}</span>
                  <span className="shrink-0 tabular-nums text-ink-3">
                    {count === undefined
                      ? '—'
                      : `${count} item${count === 1 ? '' : 's'}${pinned ? ' · pinned' : ''}`}
                  </span>
                </>
              ) : (
                /* An unwired input is the defect this card exists to show: a
                   merge missing a branch produces exactly half its items and
                   nothing anywhere says why. */
                <span className="flex min-w-0 flex-1 items-center gap-1.5 text-warn-ink">
                  <Unplug className="size-3.5 shrink-0" aria-hidden />
                  Nothing is connected to this input.
                </span>
              )}
            </li>
          );
        })}
      </ul>
      {!runId && (
        <CompactEmpty icon={Inbox}>Run the flow to see how much each branch sends.</CompactEmpty>
      )}
    </StepCard>
  );
}
