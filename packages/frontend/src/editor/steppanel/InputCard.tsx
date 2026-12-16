/**
 * What a step is about to receive, as one answer for every surface that
 * asks.
 *
 * **The card itself is no longer mounted on action steps.** The insert picker
 * is how an author pulls an upstream field into a param; a second copy of the
 * same payload sitting above the fields was the thing you scrolled past to
 * reach them. Triggers keep `DataStrip`. This file still owns `flattenItem`,
 * `sampleText`, and `useStepInput`, which DataStrip, the Code workspace, and
 * KeyValueEditor share — two readers of "what arrives here" would otherwise
 * disagree.
 */

import { useQuery } from '@tanstack/react-query';
import { ChevronLeft, ChevronRight, CornerDownLeft, Inbox, MousePointerClick } from 'lucide-react';
import { useEffect, useState } from 'react';

import { getNodeOutput } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import type { UpstreamRef } from '../params/upstream-ref';
import type { PinnedItem } from '../types';
import { CompactEmpty, StepCard } from './StepCard';
import { useInsertTarget } from './insert-target';
import { stepSource } from '../params/pill-types';

export interface InputCardProps {
  /** Ancestors of the selected step, nearest first (`upstream-steps.ts`). */
  upstreamSteps: UpstreamRef[];
  /** The run to read items from, when there is one. */
  runId?: string;
  /** Draft pinned items by node id — preferred over a run, because they
   *  are what the next run will actually use. */
  pinnedData?: Record<string, PinnedItem[]>;
  /** True when this step has no upstream at all — a trigger, or the first
   *  step of the flow. */
  isFirstStep?: boolean;
}

/** One field of the sampled item: its path, and what it held. */
interface InputField {
  path: string;
  value: unknown;
}

/** Flatten one item into `path → value` rows, one level deep per nesting.
 *
 *  Deep paths are what expressions actually reference (`customer.address.city`),
 *  so a flat list of top-level keys would leave the useful half unclickable. The
 *  walk stops at arrays: `orders[0].sku` is a real reference but offering every
 *  index of a 500-item array is a field list nobody can read. */
export function flattenItem(json: unknown, prefix = '', depth = 0): InputField[] {
  if (json == null || typeof json !== 'object' || Array.isArray(json)) return [];
  const rows: InputField[] = [];
  for (const [key, value] of Object.entries(json as Record<string, unknown>)) {
    const path = prefix ? `${prefix}.${key}` : key;
    rows.push({ path, value });
    if (depth < 2 && value != null && typeof value === 'object' && !Array.isArray(value)) {
      rows.push(...flattenItem(value, path, depth + 1));
    }
  }
  return rows;
}

/** A value, short enough to sit at the end of a row. */
export function sampleText(value: unknown): string {
  if (value === undefined) return '—';
  if (value === null) return 'null';
  if (typeof value === 'string') return value === '' ? '""' : value;
  if (Array.isArray(value)) return `${value.length} item${value.length === 1 ? '' : 's'}`;
  if (typeof value === 'object') return `{${Object.keys(value as object).length} fields}`;
  return String(value);
}

/** What a step is about to receive: the nearest ancestor, and its items.
 *
 *  Extracted from the card when the workspace needed the same answer in its
 *  Input pane. Two components asking this two ways would be two answers — one
 *  preferring pinned data and one not, say — to a question the author reads as
 *  "what arrives here", and they would disagree exactly when it mattered. */
export function useStepInput({
  upstreamSteps,
  runId,
  pinnedData,
}: Pick<InputCardProps, 'upstreamSteps' | 'runId' | 'pinnedData'>) {
  /* The nearest ancestor is the source. `upstreamIds` is breadth-first back
     from the selected step, so the direct input leads the list — which is both
     the step whose items actually arrive and the one an author means by
     "the input". */
  const source = upstreamSteps[0];
  const pinned = source ? pinnedData?.[source.id] : undefined;
  const hasPin = (pinned?.length ?? 0) > 0;

  const output = useQuery({
    queryKey: ['node-output', runId, source?.id],
    queryFn: () => getNodeOutput(runId!, source!.id),
    enabled: Boolean(runId) && Boolean(source) && !hasPin,
  });

  const items: PinnedItem[] = hasPin ? pinned! : ((output.data?.ports.main ?? []) as PinnedItem[]);
  return {
    source,
    items,
    hasPin,
    isLoading: output.isLoading,
    isError: output.isError,
  };
}

export function InputCard({ upstreamSteps, runId, pinnedData, isFirstStep }: InputCardProps) {
  const { source, items, hasPin, isLoading, isError } = useStepInput({
    upstreamSteps,
    runId,
    pinnedData,
  });
  const [index, setIndex] = useState(0);
  // A shorter list after a re-run must not leave the stepper past the end.
  useEffect(() => {
    setIndex((current) => (current < items.length ? current : 0));
  }, [items.length]);

  const target = useInsertTarget();

  /* **This branch no longer means "the trigger".** Since the trigger's own
     `DataStrip` took that slot, `InputCard` mounts only on non-triggers — so
     `isFirstStep` here is a step with nothing wired into it, which is a
     different fact and used to be told the same untrue sentence. Such a step
     does not start the flow; it is simply not connected yet, and saying so
     names something the author can act on. */
  if (isFirstStep || !source) {
    return (
      <StepCard title="Input" icon={Inbox}>
        <CompactEmpty icon={CornerDownLeft}>
          {isFirstStep
            ? 'Nothing is wired into this step yet, so it receives no data. Connect a step before it.'
            : 'Nothing upstream has produced data for this step yet.'}
        </CompactEmpty>
      </StepCard>
    );
  }

  const chip = (
    <span className="max-w-[150px] truncate rounded-full bg-surface-2 px-2 py-0.5 text-xs text-ink-2">
      from {source.name}
      {hasPin && ' · pinned'}
    </span>
  );

  if (items.length === 0) {
    return (
      <StepCard title="Input" icon={Inbox} accessory={chip}>
        <CompactEmpty icon={Inbox}>
          {isLoading
            ? 'Loading what this step will receive…'
            : isError
              ? `Couldn’t load ${source.name}’s output.`
              : `Run the flow to see what ${source.name} sends this step.`}
        </CompactEmpty>
      </StepCard>
    );
  }

  const item = items[Math.min(index, items.length - 1)];
  const fields = flattenItem(item?.json);

  return (
    <StepCard title="Input" icon={Inbox} accessory={chip}>
      {/* The destination, said before the click rather than discovered after
          it. Without a target the rows below are not buttons at all. */}
      <p
        className={cn(
          'flex items-center gap-1.5 text-xs',
          target ? 'text-ink-2' : 'text-ink-3',
        )}
      >
        <MousePointerClick className="size-3.5 shrink-0" aria-hidden />
        {target ? (
          <span>
            Click a field to insert it into{' '}
            <span className="font-[650] text-ink">{target.label}</span>
          </span>
        ) : (
          <span>Put the cursor in a field below, then click one of these to insert it.</span>
        )}
      </p>

      {fields.length === 0 ? (
        <CompactEmpty icon={Inbox}>This item has no fields on it.</CompactEmpty>
      ) : (
        /* C-B4 — a hard cap and an internal scroll.
           The card is *above* the fields it is about, so its height is charged
           to everything below it: a step whose upstream emits forty fields put
           the Code editor, the Inputs card and the run button off the bottom of
           a 360px dock, and the panel read as "too long" when what was long was
           one list inside it. Capped, the card stays a reference you glance at
           and the fields you are actually filling in stay on screen. The list
           scrolls; nothing is hidden behind navigation. */
        <ul className="max-h-[220px] divide-y divide-line overflow-y-auto rounded-btn border border-line">
          {fields.map((field) => (
            <li key={field.path}>
              <button
                type="button"
                disabled={!target}
                onClick={() => target?.insert(stepSource(source.id), field.path)}
                title={
                  target
                    ? `Insert ${field.path} into ${target.label}`
                    : 'Put the cursor in a field first'
                }
                className={cn(
                  'flex w-full min-w-0 items-center gap-2 px-2.5 py-1.5 text-left',
                  target ? 'hover:bg-hover' : 'cursor-default',
                )}
              >
                <code className="min-w-0 shrink-0 truncate font-mono text-xs text-ink">
                  {field.path}
                </code>
                <span className="min-w-0 flex-1 truncate text-right font-mono text-xs text-ink-3">
                  {sampleText(field.value)}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}

      {/* The stepper. Only when there is more than one item — a "1 of 1" with
          two dead arrows is chrome charged for a choice nobody has. */}
      {items.length > 1 && (
        <div className="flex items-center justify-between gap-2 text-xs text-ink-3">
          <button
            type="button"
            disabled={index === 0}
            onClick={() => setIndex((current) => current - 1)}
            aria-label="Previous input item"
            className="touch-target rounded-sm p-0.5 hover:bg-hover disabled:pointer-events-none disabled:opacity-40"
          >
            <ChevronLeft className="size-3.5" aria-hidden />
          </button>
          <span className="tabular-nums">
            Showing item {index + 1} of {items.length}
          </span>
          <button
            type="button"
            disabled={index >= items.length - 1}
            onClick={() => setIndex((current) => current + 1)}
            aria-label="Next input item"
            className="touch-target rounded-sm p-0.5 hover:bg-hover disabled:pointer-events-none disabled:opacity-40"
          >
            <ChevronRight className="size-3.5" aria-hidden />
          </button>
        </div>
      )}
    </StepCard>
  );
}
