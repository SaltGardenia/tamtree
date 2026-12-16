/**
 * Canvas controls that stay tappable however far the canvas is zoomed out.
 *
 * Everything on the canvas lives inside React Flow's zoom transform, so a
 * control declared at 44px paints at `44 × zoom` on screen. `fitView` lands on
 * ~0.65 in iPad portrait, where the phase-2 expand pill measured **28.9px** —
 * well under the 44px floor phase 1 set, and measured rather than estimated:
 * it is what made the portrait case of `workflow-v3-phase2.spec.ts` fail before
 * the assertion was weakened to read the control's own CSS height.
 *
 * The fix is to counter-scale the *control*, not the tile: the tile is the
 * shape of the workflow and is supposed to shrink. The exposed band is zoom
 * 0.6 → 1.0 (below 0.6 the labels and pills hide entirely), which is most of
 * the time on a tablet, because that is exactly where `fitView` puts a flow of
 * any size.
 *
 * **Coarse pointers only.** On a mouse the current sizes are correct and
 * counter-scaling would make controls balloon as you zoom out. The gate is the
 * `canvas-counter` utility's own `pointer: coarse` media query; this module
 * only supplies the number, because the value is dynamic and Tailwind cannot
 * template it into a class (the same constraint `tiles.ts` documents for its
 * colour pairs).
 */

import { useStore } from '@xyflow/react';

import { FRAME_HEADER } from '../subflow/subflow-projection';

/** Past this the control would grow without bound as the canvas zooms out —
 *  2.2 is zoom ≈ 0.45, below which the tile is a chip and its controls are
 *  hidden anyway. */
export const MAX_COUNTER_SCALE = 2.2;

/** How much to grow a canvas control so it lands at its declared size on
 *  screen. Never shrinks anything: above zoom 1 a control is already over the
 *  floor, and growing it there would make a zoomed-in canvas look broken. */
export function counterScale(zoom: number, cap: number = MAX_COUNTER_SCALE): number {
  if (!Number.isFinite(zoom) || zoom >= 1) return 1;
  if (zoom <= 0) return cap;
  return Math.min(1 / zoom, cap);
}

/** The live counter-scale for the canvas this component is rendered inside.
 *  One hook so `TamtreeNode` and `SubflowGroupNode` cannot drift apart.
 *
 *  `cap` is for a control inside a box it must not outgrow: the sub-workflow
 *  frame's header is a fixed 56px, so its buttons can only grow to 56/44 before
 *  they hang out of the bar they sit in. Capping is the honest trade — those
 *  two controls stop short of the floor at deep zoom-out rather than spilling
 *  over the frame — and it beats raising `FRAME_HEADER`, which is shared with
 *  the projection's geometry and would move the frame's contents for everyone,
 *  mouse users included. */
export function useCanvasCounterScale(cap?: number): number {
  return useStore((state) => counterScale(state.transform[2], cap));
}

/** The touch floor phase 1 set — Apple's HIG minimum. */
export const TAP_FLOOR_PX = 44;

/** The cap for a control inside the sub-workflow frame's header: the header's
 *  own height over the floor the control is trying to reach. Derived from
 *  `FRAME_HEADER` rather than from a copy of 56, so raising the frame header
 *  raises this with it. */
export const FRAME_HEADER_COUNTER_CAP = FRAME_HEADER / TAP_FLOOR_PX;

/** The inline style a counter-scaled control carries. Paired with the
 *  `canvas-counter` utility, which applies it only on a coarse pointer.
 *
 *  `transformOrigin` matters: a control anchored to a tile's right edge must
 *  grow away from the tile, not over it. */
export function counterScaleStyle(
  scale: number,
  origin:
    | 'center'
    | 'left center'
    | 'right center'
    | 'top center'
    /** A control hung off a tile's outer top-left corner: it has to grow up and
     *  left, away from the tile, which is an origin at its own bottom-right. */
    | 'bottom right' = 'center',
): React.CSSProperties {
  return {
    ['--canvas-counter' as string]: String(scale),
    ['--canvas-counter-origin' as string]: origin,
  };
}

/**
 * Make a canvas control respond to a real tap.
 *
 * A tap on a canvas control did nothing in an emulated-touch context while
 * clicking worked everywhere; phase 2 recorded it as a harness limitation and
 * weakened the test around it. It is not one. Chromium synthesizes a `click`
 * from a touch sequence only when nothing calls `preventDefault` on the way —
 * and React Flow's pane and node handlers do exactly that to own panning and
 * dragging, so the synthetic click never arrives for an element inside the
 * canvas. `nodrag`/`nopan` stop the *gesture*; they do not put the click back.
 *
 * So a canvas control activates on `pointerup` as well, for touch pointers
 * only — a mouse still goes through `click`, which is what keyboard activation
 * produces too, so neither route fires twice.
 */
export function canvasTapProps(handler: () => void): {
  onPointerUp: (event: React.PointerEvent) => void;
} {
  return {
    onPointerUp: (event) => {
      if (event.pointerType !== 'touch') return;
      event.stopPropagation();
      event.preventDefault();
      handler();
    },
  };
}
