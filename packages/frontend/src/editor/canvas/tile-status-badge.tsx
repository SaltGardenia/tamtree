/**
 * The run-status corner badge — **the canvas's, and the run map's.**
 *
 * Lifted out of `TamtreeNode` under the same rule that moved `tileState` and
 * `STATE_CLASS` into `tiles.ts`: a run surface that draws its own picture of a
 * node forks the vocabulary the editor spent a phase making consistent. The run
 * map had a seven-entry tone table and a lucide glyph of its own, which is a
 * second answer to a question this file already answers.
 *
 * A `.tsx` beside `tiles.ts` rather than in it, because this half of the tile
 * is markup and that half is strings and a pure function.
 */

import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';
import { RUN_STATUS_GLYPH, RUN_STATUS_WORD } from '../../components/runs/run-status';
import type { TileRunState } from '../run/run-graph';

/**
 * The run-status corner badge.
 *
 * History worth keeping, because this has now moved twice. It began as a 19px
 * icon-in-circle; shrank it to a 13px colour-only dot, on the grounds that
 * the *lucide* icon inside it did not survive the tile shrinking from 72px to
 * 60px. restores a glyph, because colour alone is the whole problem: a
 * running tile, a succeeded tile and a failed tile were told apart by hue and
 * nothing else, which fails anyone who cannot separate those hues and fails
 * everyone at the zoom where a tile is 30px and its border is one pixel.
 *
 * What makes it work this time is that the glyph is *text* — `✓` at `text-xs`,
 * extrabold — not a stroked icon at that size, which is what actually stopped
 * reading. The prototype draws the same badge at the same proportion (21px on
 * its ~68px tile; 19 on 60 here), so this is a return to a size that has been
 * looked at, not a revert. Its 11px type becomes `text-xs`: the scale is six
 * steps and only six, and `page-conformance` enforces it.
 *
 * **`fill`, and why success is not a solid disc.** Every badge used to be a
 * saturated disc with a white glyph. The run detail design
 * (`tamtreerundetail.html`) draws two treatments and says why in its own CSS:
 * *"Success is the expected outcome — it is marked, not shouted. Only the
 * states that need a person get a solid fill, which also makes failures read
 * faster."* So `succeeded` and `skipped` are a wash with the state's own ink
 * on top, and `failed` / `waiting` / `running` — the three a reader is meant to
 * do something about — keep the solid disc. On a map of forty finished tiles
 * that is the difference between one red mark you find instantly and forty
 * green ones you have to look past first.
 *
 * `role="status"` and the label are unchanged: `Running` / `Done` /
 * `Failed` / `Skipped` still announce, and now the glyph says the same thing
 * to the eye.
 */
function StatusBadge({
  color,
  ink,
  label,
  glyph,
  pulse = false,
  decorative = false,
}: {
  color: string;
  /** Set for a **washed** badge: `color` becomes a tint behind this ink rather
   *  than a solid disc under a white glyph. See the module header — the states
   *  that need a person stay solid, and the expected outcomes wash. */
  ink?: string;
  /** The default word for this state; a caller may override it (`badgeFor`). */
  label: string;
  glyph?: ReactNode;
  pulse?: boolean;
  decorative?: boolean;
}) {
  /* No glyph — `idle`'s "Ready" — stays the quiet 13px dot it has been. There
     is no outcome to spell out, and a badge that shouts "nothing has happened"
     on every tile of an unrun flow is the loudest thing on the canvas. */
  const bare = glyph === undefined;
  const washed = ink !== undefined;
  return (
    <span
      role={decorative ? undefined : 'status'}
      aria-hidden={decorative || undefined}
      aria-label={decorative ? undefined : label}
      title={label}
      className={cn(
        'absolute z-[2] grid place-items-center rounded-full border-page',
        bare
          ? '-right-[4px] -top-[4px] h-[13px] w-[13px] border-[2.5px]'
          : '-right-[6px] -top-[6px] h-[19px] w-[19px] border-2 text-xs font-extrabold leading-none',
        !bare && !washed && 'text-white',
        pulse && 'tamtree-status-pulse',
      )}
      style={
        washed
          ? {
              background: `color-mix(in srgb, ${color} 16%, var(--surface))`,
              color: ink,
              /* The wash's own edge, in place of the solid's halo: without one
                 a pale disc on a pale tile has no outline of its own, and the
                 glyph reads as floating on the tile rather than sitting in a
                 mark. */
              boxShadow: `inset 0 0 0 1px color-mix(in srgb, ${color} 34%, transparent)`,
            }
          : {
              background: color,
              boxShadow: `0 0 0 2px color-mix(in srgb, ${color} 22%, transparent)`,
            }
      }
    >
      {glyph}
    </span>
  );
}

/** The badge's spinner. Two turning arcs would be a lucide icon at 9px; this is
 *  a bordered circle with one contrasting edge, which is legible at any size
 *  because it is a shape rather than a drawing. */
function BadgeSpinner() {
  return (
    <span
      aria-hidden
      className="tamtree-badge-spin block h-[9px] w-[9px] rounded-full border-2 border-white/45 border-t-white"
    />
  );
}

/**
 * The corner badge for a tile's run state, or nothing. `queued` deliberately
 * has none — see the canvas's call site.
 *
 * `options.label` overrides the announced word, for a caller whose surface has
 * already resolved one: `cardStateWord` turns *"nothing has run here"* into
 * **Queued** or **Didn't run** depending on whether the run is over, and the
 * canvas — which is a picture of a workflow, not of a run — cannot make that
 * distinction and says *Ready*.
 *
 * `options.decorative` drops the live region, for a caller that has already put
 * the same word in its own accessible name. The run map's tile is a `<button>`
 * labelled `Pay — Done`; a `role="status"` inside it announces *Done* a second
 * time, from a region that never changes.
 */
export function badgeFor(
  runState: TileRunState,
  options: { label?: string; decorative?: boolean } = {},
): ReactNode {
  switch (runState) {
    case 'running':
      return <StatusBadge {...options} color="var(--running)" label="Running" glyph={<BadgeSpinner />} pulse />;
    /* No spinner and no pulse — the two things that say "working". A pause
       glyph, because that is what a gate does to a run. */
    case 'waiting':
      return (
        <StatusBadge
          {...options}
          color="var(--warn)"
          label={RUN_STATUS_WORD.awaiting_human}
          glyph={RUN_STATUS_GLYPH.awaiting_human}
        />
      );
    /* Washed, not solid — the expected outcome, marked rather than shouted. */
    case 'succeeded':
      return (
        <StatusBadge
          {...options}
          color="var(--good)"
          ink="var(--good-ink)"
          label={RUN_STATUS_WORD.succeeded}
          glyph={RUN_STATUS_GLYPH.succeeded}
        />
      );
    case 'failed':
      return (
        <StatusBadge
          {...options}
          color="var(--danger)"
          label={RUN_STATUS_WORD.failed}
          glyph={RUN_STATUS_GLYPH.failed}
        />
      );
    case 'skipped':
      return (
        <StatusBadge
          {...options}
          color="var(--ink-3)"
          ink="var(--ink-3)"
          label="Skipped — the run went another way"
          glyph={RUN_STATUS_GLYPH.skipped}
        />
      );
    case 'idle':
      return <StatusBadge {...options} color="var(--line-2)" label="Ready" />;
    default:
      return null;
  }
}
