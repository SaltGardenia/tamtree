/**
 * PreviousRunPicker — start from a payload this flow has already received.
 *
 * ## Why this row shape, and not the one the competition ships
 *
 * Power Automate has this feature and it is the reason people put up with the
 * rest of its test story. Its list is five rows of `Succeeded · 17 hours ago`,
 * identical except for the timestamp, and choosing between them is guesswork —
 * the thing you are actually choosing is a *payload*, and the payload is the
 * one column it does not show.
 *
 * So the fourth column here is the payload's first fields. Three consequences,
 * each of which is the point:
 *
 * - The choice is between payloads, not between timestamps.
 * - A run that carried nothing says **`no data`**, in words. An empty-looking
 *   row reads as a row that failed to load.
 * - **A failed run is a first-class row.** Reproducing a failure is the single
 *   most common reason to want a past payload, and it is the row a "pick a
 *   successful run" list buries.
 *
 * Nothing here parses. `ports.main` is already `list[{json, binary}]` — the
 * item boundaries were decided when the run happened — so a run that emitted
 * twelve items yields a twelve-item fixture with nothing to disambiguate.
 */

import { useQueries, useQuery } from '@tanstack/react-query';
import { useState } from 'react';

import { RunStatusBadge } from '../../components/runs/RunStatusBadge';
import { Button, Timestamp } from '../../components/ui';
import { getNodeOutput, listRuns, type StudioRun } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import type { PinnedItem } from '../types';

/** Ten is what the panel can show without becoming a page of its own, and more
 *  than anyone scrolls to find "the one from this morning". */
const LIMIT = 10;

/** Payloads are fetched for the visible rows, one indexed row plus one object
 *  fetch each. A batched endpoint is not justified for a picker this size;
 *  revisit if it ever grows paging. */
export interface PreviousRunPickerProps {
  flowId: string;
  /** The trigger whose output is the payload — a run's *start*, not its end. */
  nodeId: string;
  onUse: (items: PinnedItem[], run: StudioRun) => void;
  onCancel: () => void;
}

type Filter = 'all' | 'succeeded' | 'failed';

export function PreviousRunPicker({ flowId, nodeId, onUse, onCancel }: PreviousRunPickerProps) {
  const [filter, setFilter] = useState<Filter>('all');
  const [chosen, setChosen] = useState<string | null>(null);

  const runs = useQuery({
    queryKey: ['runs', flowId, filter],
    queryFn: () =>
      listRuns({
        flowId,
        limit: LIMIT,
        ...(filter === 'all' ? {} : { status: filter }),
      }),
  });
  const rows = runs.data?.items ?? [];

  /* The payload of each visible row. Keyed the same way `InputCard` and
     `NodeOutputPreview` key theirs, so a row already looked at anywhere in the
     editor is already in cache. */
  const payloads = useQueries({
    queries: rows.map((run) => ({
      queryKey: ['node-output', run.id, nodeId],
      queryFn: () => getNodeOutput(run.id, nodeId),
      // A run that never reached this node has no output; a 404 is an answer,
      // not a failure worth retrying three times inside a picker.
      retry: false,
    })),
  });

  const chosenIndex = rows.findIndex((run) => run.id === chosen);
  const chosenItems =
    chosenIndex >= 0 ? ((payloads[chosenIndex]?.data?.ports.main ?? []) as PinnedItem[]) : [];

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-1" role="group" aria-label="Filter runs">
        {(['all', 'succeeded', 'failed'] as const).map((value) => (
          <button
            key={value}
            type="button"
            aria-pressed={filter === value}
            onClick={() => setFilter(value)}
            className={cn(
              'touch-target rounded-sm border px-2 py-1 text-xs font-semibold transition-colors',
              filter === value
                ? 'border-brand-soft-2 bg-brand-soft text-brand-ink'
                : 'border-transparent text-ink-3 hover:bg-surface-2',
            )}
          >
            {value === 'all' ? 'All' : value === 'succeeded' ? 'Succeeded' : 'Failed'}
          </button>
        ))}
      </div>

      {runs.isLoading && <p className="text-xs text-ink-3">Loading this workflow’s runs…</p>}
      {runs.isError && (
        <p className="text-xs text-danger-ink">Couldn’t load this workflow’s runs.</p>
      )}
      {!runs.isLoading && !runs.isError && rows.length === 0 && (
        <p className="text-xs leading-snug text-ink-3">
          {filter === 'all'
            ? 'This workflow hasn’t run yet, so there is no past payload to take.'
            : `No ${filter} runs yet.`}
        </p>
      )}

      {rows.length > 0 && (
        <ul
          className="divide-y divide-line overflow-hidden rounded-btn border border-line"
          role="radiogroup"
          aria-label="Previous runs"
        >
          {rows.map((run, index) => {
            const query = payloads[index];
            const items = (query?.data?.ports.main ?? []) as PinnedItem[];
            return (
              <li key={run.id}>
                <button
                  type="button"
                  role="radio"
                  aria-checked={chosen === run.id}
                  onClick={() => setChosen(run.id)}
                  className={cn(
                    'flex w-full min-w-0 items-center gap-2 px-2.5 py-1.5 text-left',
                    chosen === run.id ? 'bg-brand-soft' : 'hover:bg-hover',
                  )}
                >
                  <RunStatusBadge status={run.status} />
                  <span className="shrink-0 text-xs text-ink-3">
                    <Timestamp iso={run.created_at} format="relative" />
                  </span>
                  <code className="shrink-0 font-mono text-xs text-ink-3">
                    #{run.id.slice(-6)}
                  </code>
                  <span className="min-w-0 flex-1 truncate text-right font-mono text-xs text-ink-2">
                    {payloadSummary(items, query?.isLoading ?? false, query?.isError ?? false)}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}

      <div className="flex items-center justify-end gap-1.5">
        <Button variant="ghost" size="sm" onClick={onCancel}>
          Cancel
        </Button>
        <Button
          size="sm"
          disabled={chosenIndex < 0 || chosenItems.length === 0}
          onClick={() => {
            const run = rows[chosenIndex];
            if (run) onUse(chosenItems, run);
          }}
        >
          Use this
        </Button>
      </div>
      {chosenIndex >= 0 && chosenItems.length === 0 && (
        <p className="text-xs leading-snug text-ink-3">
          That run started with no data, so there is nothing to take from it.
        </p>
      )}
    </div>
  );
}

/** The payload column: the first fields, or the reason there are none. Exported
 *  because "what does a run with no payload say" is the rule this picker exists
 *  to get right, and a rule worth stating is worth testing on its own. */
export function payloadSummary(
  items: PinnedItem[],
  isLoading: boolean,
  isError: boolean,
): string {
  if (isLoading) return '…';
  if (isError) return 'no data';
  const json = items[0]?.json;
  const keys = json ? Object.keys(json) : [];
  if (keys.length === 0) return 'no data';
  const shown = keys
    .slice(0, 2)
    .map((key) => `${key}: ${short(json![key])}`)
    .join(', ');
  const more = keys.length > 2 ? ', …' : '';
  const extra = items.length > 1 ? ` +${items.length - 1} more` : '';
  return `{${shown}${more}}${extra}`;
}

function short(value: unknown): string {
  if (typeof value === 'string') return value.length > 18 ? `"${value.slice(0, 17)}…"` : `"${value}"`;
  if (value === null) return 'null';
  if (Array.isArray(value)) return `[${value.length}]`;
  if (typeof value === 'object') return '{…}';
  return String(value);
}
