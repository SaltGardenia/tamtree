import { createContext, useContext, type ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

/**
 * Set by `StatStrip`: its tiles are cells of one bordered row, so the strip
 * draws the frame and the dividers and a tile drops its own border, radius and
 * fill. A `StatTile` rendered on its own keeps its frame.
 */
export const StatTileInStripContext = createContext(false);

/** A single hero number with its label and a plain-language detail line —
 * shared by DashboardPage and the Trust page's "recent activity" tiles.
 * `label` stays on one line and `detail` is pinned to the bottom via
 * `margin-top:auto`, so every tile in a row lands its number on the same
 * baseline regardless of how long its own detail text runs. */
export interface StatTileProps {
  label: ReactNode;
  value: ReactNode;
  detail: ReactNode;
  /**
   * `alert` warns (warning-ink number); `danger` states a loss (danger-ink);
   * `muted` de-emphasises (e.g. a feature that isn't set up yet). Omit for the
   * default ink number.
   *
   * `danger` exists because the run detail's design paints two of a failed
   * run's four tiles red — *Stopped at step 4* and the `0` items that came out
   * of it — and `alert` was the only non-default tone here, so both rendered
   * amber. Amber is "look at this"; a run that stopped and threw away 128 items
   * is not a warning about something that might happen.
   */
  tone?: 'alert' | 'danger' | 'muted';
  /** A trend indicator next to the label. `direction` is the caller's
   * semantics, not derived from the sign of a number — e.g. spend going up
   * is not good news — so `StatTile` takes no opinion on which way is good. */
  delta?: {
    label: string;
    direction: 'up' | 'down' | 'flat';
    /** A volume (runs, spend), whose direction is no verdict: neutral ink,
     *  whichever way it moved. The screen-reader word still says which way. */
    neutral?: boolean;
  };
}

const DELTA_TONE: Record<'up' | 'down' | 'flat', string> = {
  up: 'text-good-ink',
  down: 'text-danger-ink',
  flat: 'text-ink-3',
};

const DELTA_WORD: Record<'up' | 'down' | 'flat', string> = {
  up: 'increase',
  down: 'decrease',
  flat: 'no change',
};

export function StatTile({ label, value, detail, tone, delta }: StatTileProps) {
  const inStrip = useContext(StatTileInStripContext);
  return (
    /* On its own, `px-4 py-3.5` is the design's `.tile{padding:14px 16px}`.
       In a `StatStrip` the tile is one cell of a single bordered row:
       no frame of its own, `py-3`, and a `text-xl` figure, so four
       numbers cost one short row rather than four floating cards. */
    <div
      className={cn(
        'flex flex-col bg-surface px-4',
        inStrip ? 'py-3' : 'rounded border border-line py-3.5',
      )}
    >
      {/* Wraps rather than clips: a delta that names its window ("−15 vs
          prev. 7d") does not always fit beside the label in a 2×2 phone strip. */}
      <div className="flex min-h-5 flex-wrap items-center justify-between gap-x-2">
        {/* Sentence case, 500, no tracking. Uppercase letter-spaced
            labels are kept for table headers only: three tiers of them on one
            screen (tiles, `Th`, the rail's groups) read as a template. The
            label is still told apart from the detail line by sitting above the
            figure, not by its case. */}
        <span className="whitespace-nowrap text-sm font-medium text-ink-3">
          {label}
        </span>
        {delta && (
          <span
            className={cn(
              'whitespace-nowrap text-sm font-medium tabular-nums',
              delta.neutral ? 'text-ink-3' : DELTA_TONE[delta.direction],
            )}
          >
            <span className="sr-only">{DELTA_WORD[delta.direction]}: </span>
            <span>{delta.label}</span>
          </span>
        )}
      </div>
      <div
        className={cn(
          /* The design's `.tile .v`: 24px/650 on a 1.15 line box, 5px under
             the label. It had been 26/640 on `leading-none` — a figure a step
             larger sitting a step tighter, which crowds a descender in
             `Stopped at step 4` against the detail line below it. */
          'mt-[5px] leading-[1.15] font-[650] tracking-[-0.02em] tabular-nums',
          inStrip ? 'text-xl' : 'text-[24px]',
          tone === 'alert'
            ? 'text-warn-ink'
            : tone === 'danger'
              ? 'text-danger-ink'
              : tone === 'muted'
                ? 'text-ink-3'
                : 'text-ink',
        )}
      >
        {value}
      </div>
      {/* `.tile .d` is `--ink-3` at 3px, one ink step quieter than the label
          it explains. `mt-auto` is this component's own and stays: it is what
          lands every tile's number on one baseline when the details run to
          different lengths (see the note above), and it costs nothing on the
          one-line details the design draws. */}
      <div className="mt-auto pt-[3px] text-sm text-ink-3">{detail}</div>
    </div>
  );
}
