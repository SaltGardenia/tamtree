/**
 * One run, as a row of the drawer's list.
 *
 * Trimmed against `/runs`: no Workflow column (it is this workflow), no Cost
 * column (that is a reporting question, and `/runs` is where reporting lives).
 * The **Version** column stays: the canvas is the draft, and a run of v2
 * listed under it has to say it ran v2.
 * What survives is what answers "which of these do I open" — and the **Detail**
 * column, which is the one thing this list has that a bare status column does
 * not.
 *
 * Sized at the drawer's scale, not the page's: `Table dense` sets the type for
 * every cell, so nothing here restates a size, and the two chips are asked for
 * dense by hand because they are the only parts that carry their own.
 */

import { ChevronRight, CornerDownRight } from 'lucide-react';

import { RunFailureChip } from '../../components/runs/RunFailureBanner';
import { RunStatusBadge, startedByLabel } from '../../components/runs/RunStatusBadge';
import { Badge, Td, Tr, Timestamp } from '../../components/ui';
import { formatDuration, formatRunVersion, runDurationMs } from '../../lib/ui/format';
import type { StudioRun } from '../../lib/api/flows';
import { parseRunFailure } from '../../lib/run-errors';
import { turnLabel } from '../../lib/run-grouping';
import { cn } from '../../lib/ui/utils';
import { runDetailText, runRowTone } from './run-list';
import { shortRunId } from '../run/use-editor-run';

/** Marks the row of what this editor is executing: a workflow's test run
 *  started here, or a crew's conversation open in Try it. One term for both,
 *  since both are the author's own test. Tone and word together, never tone
 *  alone. */
export function LiveHereBadge() {
  return (
    <Badge tone="live" className="shrink-0 px-1 py-0 text-xs">
      Your test
    </Badge>
  );
}

export interface RunRowProps {
  run: StudioRun;
  /** The run the editor is currently showing. Its row is tinted, so coming
   *  back to the list from a run says where you were. */
  pinned: boolean;
  /** The run this editor started and is executing: marked "Your test". */
  live?: boolean;
  onSelect: (runId: string) => void;
  /** One turn of an expanded chat — indented under its conversation row
   *  and marked with ⤷, so the indent is not the only cue. */
  turnRow?: boolean;
}

export function RunRow({ run, pinned, live = false, onSelect, turnRow = false }: RunRowProps) {
  const turn = turnLabel(run.turn);
  const failure = run.status === 'failed' ? parseRunFailure(run.error) : null;
  const detail = runDetailText(run);
  return (
    <Tr
      interactive
      aria-current={pinned ? 'true' : undefined}
      className={cn(pinned && 'bg-brand-soft-2')}
      onClick={() => onSelect(run.id)}
      /* Keyboard-reachable as a row, not only as a link inside one: the whole
         row is the target, and a tab stop that lands somewhere smaller than
         the thing you click is a different control wearing its clothes. */
      tabIndex={0}
      onKeyDown={(event) => {
        if (event.key !== 'Enter' && event.key !== ' ') return;
        event.preventDefault();
        onSelect(run.id);
      }}
    >
      <Td tone={runRowTone(run.status)}>
        <span className="flex flex-wrap items-center gap-1.5">
          <RunStatusBadge dense status={run.status} />
          {/* One word of blame beside "Failed" — the same chip `/runs` uses,
              from the same taxonomy. */}
          {failure && <RunFailureChip dense failure={failure} />}
        </span>
      </Td>
      <Td className="whitespace-nowrap text-ink-2">
        <span className={cn('flex items-center gap-1.5', turnRow && 'pl-3')}>
          {turnRow && <CornerDownRight className="h-3 w-3 shrink-0 text-ink-3" aria-hidden />}
          {turn && <span>{turn}</span>}
          <span className="font-mono">#{shortRunId(run.id)}</span>
          {live && <LiveHereBadge />}
        </span>
      </Td>
      {/* Which definition ran. The canvas above is the draft, so a row that
          ran v2 has to say so — otherwise its steps read as the draft's. */}
      <Td className={cn('whitespace-nowrap', run.flow_version > 0 ? 'text-ink-2' : 'text-ink-3')}>
        {formatRunVersion(run.flow_version)}
      </Td>
      <Td className="whitespace-nowrap text-ink-3"><Timestamp iso={run.created_at} /></Td>
      <Td numeric className="text-ink-3">
        {formatDuration(runDurationMs(run))}
      </Td>
      <Td numeric className="text-ink-2">
        {run.step_count}
      </Td>
      <Td className="whitespace-nowrap text-ink-2">{startedByLabel(run)}</Td>
      <Td className="max-w-0">
        {/* The column that makes a page of runs scannable. Truncated rather
            than wrapped: rows of even height are what "scannable" means, and
            the full sentence is one click away in the run itself. */}
        <span
          title={detail.step ? `${detail.step} — ${detail.text}` : detail.text}
          className={cn(
            'block truncate',
            detail.tone === 'danger' ? 'text-danger-ink' : 'text-ink-3',
          )}
        >
          {detail.step && <span className="font-semibold">{detail.step} — </span>}
          {detail.text}
        </span>
      </Td>
      <Td numeric className="w-6 text-ink-3">
        <ChevronRight className="ml-auto h-3.5 w-3.5" aria-hidden />
      </Td>
    </Tr>
  );
}
