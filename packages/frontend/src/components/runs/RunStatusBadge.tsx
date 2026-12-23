/**
 * Run/step status → the demo's `.badge` vocabulary (status colors stay
 * reserved for state; copy in plain language — "Waiting for you", never
 * `awaiting_human`). Shared by the runs list, the run detail, and any
 * future screen that shows a run.
 *
 * **: icon + word + colour, never colour alone.** The dot this badge used
 * to carry said only *there is a state here*; a glyph says which one, and the
 * three statuses that had no dot at all — queued, stopped, skipped — said
 * nothing but their tint, which is the exact case 1.4.1 exists for.
 *
 * ** (phase 2): the words are the plain ones, and there is one set of
 * them.** `Succeeded` became **Done** and `Cancelled` became **Stopped** — the
 * first because "succeeded" is a word about a process rather than about a
 * person's work, the second because *Stopped* is what the button that did it
 * says and the reader should recognise their own action. The map is exported
 * because it was being re-typed: `RunChip` kept a second copy, `statusWord`
 * a third, and a run described as *Succeeded* on the canvas chip and *Done*
 * on the page beside it is worse than either word alone.
 */

import { cn } from '../../lib/ui/utils';
import { RUN_STATUS_ICON, RUN_STATUS_WORD, runStatusTone } from './run-status';

/* The words, the glyphs and the tones moved to `run-status.ts`, which is now
   the one place a status becomes anything. Re-exported here because this module
   was their home and a dozen call sites import them from it — one hop, so a
   reader who lands on the badge still reaches the vocabulary from it. */
export { RUN_STATUS_ICON, RUN_STATUS_WORD };

export function RunStatusBadge({
  status,
  dense,
  label: override,
}: {
  status: string;
  dense?: boolean;
  /**
   * The word, where the caller knows better than the map does. Only two states
   * need it and both are the detail pane's: `idle` reads *Queued* or *Didn't
   * run* depending on whether the run is over, and `stale` is not a run state
   * at all (see `statusWord`, which is where that decision lives). Everything
   * else must leave this alone — a second word for a state the map already
   * names is the split vocabulary closed.
   */
  label?: string;
}) {
  const tint = runStatusTone(status).soft;
  const label = override ?? RUN_STATUS_WORD[status] ?? status;
  const Icon = RUN_STATUS_ICON[status];
  return (
    <span
      className={cn(
        'inline-flex items-center whitespace-nowrap rounded-full font-semibold',
        // `dense` is the run drawer's scale (see `Table`'s density note): the
        // badge sits in a 12px row beside a 12px tree, and a 14px pill in it is
        // the loudest thing on a surface where status is not the headline.
        dense
          ? 'gap-1 px-1.5 py-0.5 text-xs'
          : /* A 22px pill, sentence case, outlined in its own colour at 25%.
               **The outline is the point.** The soft fills are 4–6% tints, and
               against the hero's `--band` ground a borderless one is invisible
               — which is why the shipped hero read as the plain word *Done*
               where the design reads as a chip. `border-current` rather than a
               tint per state: one rule, and it cannot drift from the fill.
               It was full-ink, 700 and uppercase on `.04em` (the design's
               `.badge`), and a Runs page of "DONE DONE DONE" read as alarm
               rather than state; a later pass quieted it the way it
               quieted `Badge`, keeping the outline but at 25%. */
            'h-[22px] gap-[5px] border border-current/25 px-2 text-xs font-semibold',
        tint,
      )}
    >
      {/* `aria-hidden`, always: the word is right there, and an icon that
          announced itself would make every badge read its status twice. */}
      {Icon && (
        <Icon
          aria-hidden
          strokeWidth={2.5}
          className={cn(dense ? 'size-3' : 'size-3.5', status === 'running' && 'animate-spin')}
        />
      )}
      {label}
    </span>
  );
}

/** Plain-language "Started by" copy: draft test runs read as manual tests. */
/** Who stopped a cancelled run, for the run header; null when nobody is
 *  recorded (the run was not stopped, or ran before it was recorded). The
 *  value is a principal (`user:<id>`, an API key's) or `budget` / `system`
 *  for the engine's own stops. */
export function stoppedByLabel(run: {
  status: string;
  stopped_by?: string | null;
  stopped_by_name?: string | null;
}): string | null {
  const who = run.stopped_by;
  if (run.status !== 'cancelled' || !who) return null;
  if (who === 'budget') return 'the budget limit';
  if (who === 'system') return 'a newer message';
  if (who.startsWith('user:')) return run.stopped_by_name || 'a person';
  if (who.startsWith('apikey:') || who.startsWith('api_key:')) return 'an API key';
  if (who.startsWith('visitor:')) return 'a widget visitor';
  return 'the API';
}

/** The run header's "Started by …" and, for a stopped run that recorded it,
 *  "Stopped by …". */
export function originItems(
  run: Parameters<typeof startedByLabel>[0] & Parameters<typeof stoppedByLabel>[0],
): string[] {
  const stopped = stoppedByLabel(run);
  return [`Started by ${startedByLabel(run)}`, ...(stopped ? [`Stopped by ${stopped}`] : [])];
}

export function startedByLabel(run: { flow_version: number; trigger_type: string }): string {
  if (run.flow_version === 0) return 'Manual test';
  const labels: Record<string, string> = {
    api: 'API',
    webhook: 'Webhook',
    schedule: 'Schedule',
    chat: 'Chat',
  };
  return labels[run.trigger_type] ?? run.trigger_type;
}
