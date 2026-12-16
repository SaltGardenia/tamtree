/**
 * The progress track — **one segment per step, coloured by what happened to
 * it**, with `4 of 6 steps` at its right.
 *
 * Not a percentage bar. A run is a sequence of discrete steps and the useful
 * picture is *which* of them went how: a failed run reads green, green, green,
 * red, grey, grey, and the diagnosis is available before the lede above it has
 * been read. A single fill at 50% says only that half of something happened.
 *
 * **`role="progressbar"`, and the segments are decoration.** Assistive tech
 * gets one control with `aria-valuenow`/`aria-valuetext` rather than a row of
 * anonymous spans; the segments are `aria-hidden` and carry their step's name
 * in a `title` for the pointer. Colour is never the only carrier — the label
 * beside it says the same fact in words, which is the rule applied to
 * something that is not a badge.
 *
 * **No measure of its own** — it takes the width its slot gives it, which is
 * the whole hero (`PageHeader`'s `below`). It used to cap at `max-w-[760px]`,
 * copied off the prototype's `.lede`; but the lede is prose, where a measure is
 * what makes it readable, and this is a picture of the run, where a measure is
 * just a bar that stops. The prototype's own track is `flex:1` across a
 * full-width hero.
 */

import { cn } from '../../lib/ui/utils';
import type { RunOverallStatus } from './runtree/run-detail';
import type { RunProgress } from './run-hero';

/**
 * Above this many steps, one segment per step stops being readable and
 * the track becomes a single proportional bar with the same label.
 *
 * Forty is where a 760px hero gives each segment under 17px including its gap,
 * which is about where a segment stops reading as a step and starts reading as
 * texture. The **label** is the part that still answers the question at any
 * length, so it is what survives the switch.
 */
export const SEGMENTED_MAX_STEPS = 40;

/** A segment's fill per state. `idle` gets the track's own colour — a step
 *  that has not run is the *absence* of a segment, not a grey one, and the two
 *  read differently at 5px. */
const SEGMENT_FILL: Partial<Record<RunOverallStatus, string>> = {
  succeeded: 'bg-[color-mix(in_srgb,var(--good)_55%,transparent)]',
  failed: 'bg-danger',
  awaiting_human: 'bg-warn',
  running: 'bg-running',
  cancelled: 'bg-line-2',
  skipped: 'bg-line-2',
  stale: 'bg-line-2',
};

/** The proportional bar's one colour, above `SEGMENTED_MAX_STEPS`: the run's
 *  own state, since there are no per-step segments left to carry it. */
const BAR_FILL: Partial<Record<RunOverallStatus, string>> = {
  failed: 'bg-danger',
  awaiting_human: 'bg-warn',
  running: 'bg-running',
};

export interface RunProgressTrackProps {
  progress: RunProgress;
  /** The run's own status — what colours the long-run bar, and what a reader
   *  of the label is being told about. */
  status: RunOverallStatus;
  className?: string;
}

export function RunProgressTrack({ progress, status, className }: RunProgressTrackProps) {
  const { segments, done, total, label } = progress;
  if (total === 0) return null;
  const segmented = total <= SEGMENTED_MAX_STEPS;

  return (
    <div className={cn('flex items-center gap-2.5', className)}>
      <div
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={total}
        aria-valuenow={done}
        aria-valuetext={label}
        aria-label="Steps finished"
        className="flex h-[5px] flex-1 gap-[2px] overflow-hidden rounded-full bg-surface-2"
      >
        {segmented ? (
          segments.map((segment) => (
            <span
              key={segment.id}
              aria-hidden
              title={`${segment.name} — ${segment.state}`}
              className={cn('flex-1 rounded-full', SEGMENT_FILL[segment.state])}
            />
          ))
        ) : (
          /* One bar, still measured in steps rather than in a percentage the
             label would then have to translate back. */
          <span
            aria-hidden
            className={cn(
              'rounded-full transition-[width] duration-[var(--base)]',
              BAR_FILL[status] ?? 'bg-[color-mix(in_srgb,var(--good)_55%,transparent)]',
            )}
            style={{ width: `${Math.round((done / total) * 100)}%` }}
          />
        )}
      </div>
      <span className="shrink-0 text-sm whitespace-nowrap text-ink-3 tabular-nums">{label}</span>
    </div>
  );
}
