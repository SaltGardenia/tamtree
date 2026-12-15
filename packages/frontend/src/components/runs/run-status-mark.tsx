/**
 * The status disc, as markup — `run-status.ts`'s vocabulary, drawn.
 *
 * A `.tsx` beside `run-status.ts` rather than in it, for the reason
 * `tile-status-badge.tsx` gives for sitting beside `tiles.ts`: this half is
 * markup and that half is strings and a pure function.
 */

import { cn } from '../../lib/ui/utils';
import {
  RUN_STATUS_GLYPH,
  RUN_STATUS_ICON,
  RUN_STATUS_URGENT,
  runStatusTone,
} from './run-status';

/**
 * The status disc — a round mark carrying the state's glyph in the state's
 * colour.
 *
 * Named `RunStatusMark` rather than `StatusDot`, which is what it was called
 * inside `RunTree`: `components/ui/meta-bar.tsx` **also** exports a `StatusDot`,
 * a 7px haloed dot on a different tone type, and both appeared on the run detail
 * page. Two components with one name is a thing that reads correctly in every
 * file and wrongly across them.
 *
 * `running` and `idle` keep hand-drawn *shapes* rather than glyphs, and that is
 * not a fork: a pulsing ring and a dashed outline say "in progress" and "nothing
 * here yet" at 14px in a way no 10px icon does.
 */
export function RunStatusMark({
  status,
  /** The disc's diameter in px. 14 in a docked row, 22–24 on a page, 16 in a
   *  legend key — a size only, never a change of vocabulary. */
  size = 14,
  /** Which register the glyph comes from — see the module header. `text` is for
   *  a mark that has to match the tile's corner badge. */
  glyph = 'icon',
  className,
}: {
  status: string;
  size?: number;
  glyph?: 'icon' | 'text';
  className?: string;
}) {
  const box = { width: size, height: size };
  if (status === 'running') {
    return (
      <span
        aria-hidden
        style={box}
        className={cn(
          'shrink-0 animate-pulse rounded-full border-2 border-running bg-running-soft',
          className,
        )}
      />
    );
  }
  if (status === 'idle') {
    return (
      <span
        aria-hidden
        style={box}
        className={cn('shrink-0 rounded-full border-[1.5px] border-dashed border-line-2', className)}
      />
    );
  }
  const tone = runStatusTone(status);
  const fill = RUN_STATUS_URGENT.has(status)
    ? cn(tone.fill, 'text-white')
    : cn(
        tone.soft,
        // The wash's own edge. Without one a pale disc on a pale row has no
        // outline and the glyph reads as floating rather than sitting in a mark.
        '[box-shadow:inset_0_0_0_1px_color-mix(in_srgb,currentColor_32%,transparent)]',
      );
  /* 10px under a 20px disc, 14 above it — the two sizes every caller was
     already using, kept as a rule rather than as a prop nobody would vary
     deliberately. */
  const glyphPx = size >= 20 ? 14 : 10;
  const Icon = RUN_STATUS_ICON[status] ?? RUN_STATUS_ICON.skipped;
  return (
    <span
      aria-hidden
      style={box}
      className={cn('grid shrink-0 place-items-center rounded-full', fill, className)}
    >
      {glyph === 'text' ? (
        <span style={{ fontSize: glyphPx, lineHeight: 1 }} className="font-extrabold">
          {RUN_STATUS_GLYPH[status] ?? RUN_STATUS_GLYPH.skipped}
        </span>
      ) : (
        <Icon style={{ width: glyphPx, height: glyphPx }} strokeWidth={3} />
      )}
    </span>
  );
}
