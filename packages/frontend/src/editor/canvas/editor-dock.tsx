/**
 * The editor's side docks: drawer timing, the dock handle and collapsed button, the
 * workbench widths, and the inspector width hook.
 */

import {
  MessageSquare,
  PanelLeftClose,
  PanelLeftOpen,
  SlidersHorizontal,
  Sparkles,
  Spool,
} from 'lucide-react';
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import {
  clearInspectorWidth,
  readInspectorWidth,
  useLayoutReset,
  writeInspectorWidth,
} from '../editor-prefs';
import { EASE_STANDARD } from './easing';
import {
  clampInspectorWidth,
  inspectorWidthFromDrag,
  inspectorWidthPx,
} from '../steppanel/inspector-layout';
import { cn } from '../../lib/ui/utils';

/** `--motion-duration-short`, which is what the drawer's keyframe and its
 *  transition both run at. Duplicated here because React Flow's pan takes a
 *  number of milliseconds, not a custom property — the canvas and the panel
 *  moving for different lengths of time is exactly the mismatch the eye
 *  catches, so `tokens.test.ts` holds the two together.
 *
 *  Paired with `EASE_STANDARD`, which is `--motion-easing-standard` written as
 *  a JS function: same length *and* same curve, or the two would agree only at
 *  the ends and visibly disagree in the middle. */
export const DRAWER_MS = 200;

/** The drawer's motion, as React Flow takes it. */
export const DRAWER_PAN = { duration: DRAWER_MS, ease: EASE_STANDARD } as const;

/**
 * The dock's collapse/expand control, on the panel's own edge.
 *
 * The column used to be reserved whether or not anything wanted it: 320px of
 * composer (380 on a crew) held open while the author dragged steps around.
 * This gives it back on demand, and the *panel stays mounted* behind the
 * collapse — an in-flight composer turn or a crew-chat stream must not be
 * killed by someone asking for room.
 *
 * One control in two positions rather than two controls. Open, the handle hangs
 * off the dock's **right** edge below the floating run rail (`top-16`) — put
 * the dock on the left, and a handle that stayed on the left would be a control
 * for closing the panel sitting outside the window. Collapsed, the control is
 * the whole rail (`CollapsedDockButton`). Both are ≥44px on a coarse pointer
 * (phase-1's touch baseline) and neither is a hover-only reveal, because a
 * control you cannot find on a tablet is a column you can never get back.
 */
export function DockHandle({ open, onClick }: { open: true; onClick: () => void }) {
  return (
    <button
      type="button"
      data-testid="dock-handle"
      aria-expanded={open}
      title="Hide the panel (⌘\\)"
      onClick={onClick}
      className={cn(
        'z-30 flex items-center justify-center rounded-md border border-line-2 bg-surface text-ink-3 shadow-sm',
        'hover:border-brand hover:text-brand-ink pointer-coarse:min-h-[44px] pointer-coarse:min-w-[44px]',
        // Hangs entirely over the canvas, flush with the dock's right edge.
        // `-right-3` on a 28px control left 16px sitting on the Composer lede
        // ("Describe…"). `translate-x-full` keeps the whole button out of the
        // panel at both the 28px and the 44px coarse sizes.
        'absolute right-0 top-16 h-7 w-7 translate-x-full',
      )}
    >
      <PanelLeftClose className="h-4 w-4" aria-hidden />
      <span className="sr-only">Hide the panel</span>
    </button>
  );
}

/**
 * The collapsed dock: the rail's full height *is* the button. Nothing else
 * lives on a 52px column, so asking the author to hit the 34px badge on it was
 * a precision demand with no competing target to justify it — the badge is now
 * the affordance, not the hit area.
 *
 * It keeps `dock-handle`'s testid and `aria-expanded={false}`: to a screen
 * reader and to a test this is still the one control that reopens the column,
 * and folding the badge into it means there is no nested button to disagree
 * with about what a click on the rail does.
 */
export function CollapsedDockButton({
  onClick,
  collapsedBrand,
  children,
}: {
  onClick: () => void;
  /** Swaps the generic panel icon for the occupant's own badge so the strip
   *  reads as "Composer" (or "Thread") rather than anonymous chrome. */
  collapsedBrand?: 'composer' | 'thread';
  children?: ReactNode;
}) {
  const composer = collapsedBrand === 'composer';
  const thread = collapsedBrand === 'thread';
  return (
    <button
      type="button"
      data-testid="dock-handle"
      data-brand={collapsedBrand}
      aria-expanded={false}
      title={
        composer ? 'Show the Composer (⌘\\)' : thread ? 'Show the thread (⌘\\)' : 'Show the panel (⌘\\)'
      }
      onClick={onClick}
      className={cn(
        // `pt-3` sits on the button, not the rail around it: the badge still
        // shares the floating run pill's top edge, and the padding above it is
        // part of the hit area rather than an inert 12px lip.
        'group z-30 flex min-h-0 flex-1 flex-col items-center gap-2.5 pt-3 transition-colors',
        composer ? 'hover:bg-compose-soft' : thread ? 'hover:bg-dry-run-soft' : 'hover:bg-surface-2',
      )}
    >
      {/* Soft, not solid. The rail is a closed door, not an action — a filled
          violet tile on a 52px strip reads with the weight of the panel's own
          Send button while doing nothing but reopening a column. The wash and
          the ring say "Composer" just as clearly at a tenth the volume.
          `group-hover` moves with the rail now, so the badge still lights up
          for a click landing anywhere on the column. */}
      <span
        aria-hidden
        className={cn(
          'grid shrink-0 place-items-center',
          composer
            ? 'h-[34px] w-[34px] rounded-xl border border-compose-ring bg-compose-soft text-compose group-hover:bg-compose-soft-2'
            : thread
              ? 'h-[34px] w-[34px] rounded-xl border border-dry-run/30 bg-dry-run-soft text-dry-run-ink'
              : 'h-8 w-8 rounded-md border border-line-2 bg-surface text-ink-3 shadow-sm group-hover:border-brand group-hover:text-brand-ink',
        )}
      >
        {composer ? (
          <Sparkles className="h-[17px] w-[17px]" strokeWidth={2.25} />
        ) : thread ? (
          <Spool className="h-[17px] w-[17px]" strokeWidth={2.25} />
        ) : (
          <PanelLeftOpen className="h-4 w-4" />
        )}
      </span>
      <span className="sr-only">
        {composer ? 'Show the Composer' : thread ? 'Show the thread' : 'Show the panel'}
      </span>
      {children}
    </button>
  );
}

/**
 * How wide the reader has made the step panel, and the drag that sets it.
 *
 * Mirrors `useCodeHeight` down to the pointer capture and the double-click
 * reset, because it is the same gesture on a different axis and a second
 * dialect of it would be a second thing to get right. Three things differ, and
 * each of them is a property of *this* dock rather than a preference:
 *
 * - **The value can be `null`.** The other docks open at a default written
 *   down in JS; this one opens at a CSS `clamp` of the viewport. "Never
 *   dragged" therefore has to stay expressible all the way out to the caller,
 *   or resetting would mean pinning the panel at whatever the clamp happened
 *   to say on the monitor the reset was pressed on.
 * - **The clamp needs the viewport**, which the drag reads at pointer-down
 *   rather than on every move: a window resized mid-drag is not a thing, and
 *   `window.innerWidth` per pointer event is a layout read per frame.
 * - **Nothing here sizes anything.** The number goes up to the grid, which
 *   publishes it as `--inspector-w`; the panel then measures itself off that
 *   property like every other consumer. State that drew the panel *and* was
 *   reported upward would be the same width in two places, disagreeing for one
 *   frame on every drag.
 */
/** The drawer's width as a utility — the whole
 *  canvas column, and the whole editor below 1100 px. */
/* The drawer is a sheet over the whole canvas column: opaque, edge to edge,
   so no tile, edge, Add step pill or run dock shows through or around it. It
   never covers the Composer (`--editor-left` is that column's width). The
   40 px strip of canvas it used to leave read as the drawer sitting *on top
   of* the flow rather than replacing it; the step rail in the drawer's header
   is the orientation that strip was for. */
// Spelled out: Tailwind only compiles class names it can read whole.
export const WORKBENCH_WIDTH_CLASS = 'w-full min-[1100px]:w-[calc(100%-var(--editor-left,0px))]';

/** The drawer's tray: the ground the three panes sit on. */
export const WORKBENCH_TRAY_CLASS = 'pointer-events-auto bg-surface-2 border-l border-line-2';

export const WORKBENCH_RIGHT = '100%';

export function useInspectorWidth(onChange?: (width: number | null) => void) {
  const [width, setWidth] = useState<number | null>(() => {
    const stored = readInspectorWidth();
    return stored === null ? null : clampInspectorWidth(stored, window.innerWidth);
  });
  const [resizing, setResizing] = useState(false);
  const latest = useRef(width);
  latest.current = width;

  // Reported from an effect, so a width restored from storage reaches the grid
  // on the first render — the same argument `onPanelOpenChange` makes for the
  // open that nobody pressed.
  useEffect(() => {
    onChange?.(width);
  }, [width, onChange]);

  const startResize = useCallback((event: React.PointerEvent) => {
    const viewport = window.innerWidth;
    const startWidth = latest.current ?? inspectorWidthPx(viewport);
    const startX = event.clientX;
    setResizing(true);
    const target = event.currentTarget as HTMLElement;
    target.setPointerCapture(event.pointerId);

    const onMove = (move: PointerEvent) => {
      setWidth(inspectorWidthFromDrag(startWidth, startX, move.clientX, viewport));
    };
    const onUp = () => {
      setResizing(false);
      target.removeEventListener('pointermove', onMove);
      target.removeEventListener('pointerup', onUp);
      // One write on release rather than one per pixel, and only if the drag
      // actually moved: a click on the grip is not a preference.
      if (latest.current !== null) writeInspectorWidth(latest.current);
    };
    target.addEventListener('pointermove', onMove);
    target.addEventListener('pointerup', onUp);
  }, []);

  /** Double-click the grip, and **Reset layout** — back to "never dragged",
   *  which is the viewport clamp, rather than to a default written down here a
   *  second time. */
  const reset = useCallback(() => {
    clearInspectorWidth();
    setWidth(null);
  }, []);
  useLayoutReset(reset);

  return { width, resizing, startResize, reset };
}

export const CREW_PANEL_TABS = [
  {
    value: 'build',
    label: (
      <span className="inline-flex items-center gap-1.5">
        <SlidersHorizontal className="size-4" aria-hidden />
        Configure
      </span>
    ),
  },
  {
    value: 'test',
    label: (
      <span className="inline-flex items-center gap-1.5">
        <MessageSquare className="size-4" aria-hidden />
        Try it
      </span>
    ),
  },
] as const;
