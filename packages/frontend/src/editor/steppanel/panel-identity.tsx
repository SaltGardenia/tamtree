/**
 * The identity band at the top of an inspector panel — the tile, what you are
 * looking at, and whatever that panel keeps at its right edge.
 *
 * Extracted from `StepPanelHeader` for the crew canvas, where the crew member's panel
 * became the step panel's twin. The two headers *say* different things and
 * always will: a step has a run status, an id other steps reference and a
 * step-to-step nav; a member has a name that is a field in its own body and no
 * run of its own. One component taking both sets of props would be the
 * eleven-optional-props mistake `node-label.tsx` names for the canvas label.
 *
 * What they must share is the **drawing** — the wash is the tile's own colour,
 * the hairline is that tile's `line`, the square is `PANEL_TILE_SIZE`, the
 * title column is `min-w-0` so a long name truncates instead of pushing the
 * close button off the edge. That is here, and both spell it from here rather
 * than agreeing by coincidence, which is how the three-colours bug happened.
 */

import type { ReactNode } from 'react';

import { PANEL_TILE_RADIUS, PANEL_TILE_SIZE, type Tile } from '../canvas/tiles';

export interface PanelIdentityBandProps {
  /** The category tile this panel's object is drawn with on the canvas. The
   *  band is that tile's wash, so opening a panel is the colour of the thing
   *  you just clicked. */
  tile: Tile;
  /** What goes inside the tile square — a `NodeIcon` for a step, the kind
   *  glyph for a member. */
  icon: ReactNode;
  /** The object's name. A node, not a string, because a step's is editable in
   *  place and a member's is not. */
  title: ReactNode;
  /** The quiet line under the title: type and what it does. */
  subtitle?: ReactNode;
  /** Anything further down the title column — the step panel's "in <flow>"
   *  pill. Inside the column so it truncates with the name above it. */
  meta?: ReactNode;
  /** The right-hand cluster: a run chip, a close button. */
  aside?: ReactNode;
  /** A second row under the whole band — the step-to-step nav. */
  children?: ReactNode;
}

export function PanelIdentityBand({
  tile,
  icon,
  title,
  subtitle,
  meta,
  aside,
  children,
}: PanelIdentityBandProps) {
  return (
    <header
      className="flex flex-col gap-2.5 border-b border-solid px-3.5 pt-3.5 pb-3"
      /* The band is the *canvas tile's own wash* — open a step and the header is
         the colour of the tile you just clicked. It used to read as an untinted
         white for half the categories and as the wrong hue for the rest (a Logic
         step: indigo tile, pink header), because `Tile.soft` was a second copy
         of the colour that stopped tracking `ink`. Both are the same bug and it
         is fixed in `tiles.ts`: `soft` and `line` are now derived from `ink`, so
         this reads them rather than mixing its own.
         The hairline is the prototype's `--id-*-ln`: the wash meets the body's
         white below it, and without it the band ends in nothing. */
      style={{ background: tile.soft, borderBottomColor: tile.line }}
    >
      <div className="flex items-start gap-3">
        <span
          className="flex shrink-0 items-center justify-center border border-solid bg-surface"
          style={{
            width: PANEL_TILE_SIZE,
            height: PANEL_TILE_SIZE,
            borderRadius: PANEL_TILE_RADIUS,
            color: tile.ink,
            borderColor: `color-mix(in srgb, ${tile.ink} 30%, transparent)`,
            boxShadow: `0 4px 12px color-mix(in srgb, ${tile.ink} 16%, transparent)`,
          }}
          aria-hidden
        >
          {icon}
        </span>
        <div className="min-w-0 flex-1 pt-0.5">
          {title}
          {subtitle}
          {meta}
        </div>
        {aside && <div className="flex shrink-0 items-center gap-1.5 self-start">{aside}</div>}
      </div>

      {children}
    </header>
  );
}
