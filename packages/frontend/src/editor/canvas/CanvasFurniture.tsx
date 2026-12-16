/**
 * Canvas furniture — the minimap and viewport controls, bottom-right.
 *
 * Replaces React Flow's stock `<Controls>`, which sat bottom-left and offered
 * zoom in/out/fit/lock as four identical icon buttons with no readout. Three
 * things change, all of them things a workflow canvas is judged on:
 *
 * 1. **A minimap.** Auto-layout runs graphs off-screen fast, and until now the
 *    only way to know a step existed was to hunt for it. Nodes are painted in
 *    their category colour (`tileFor`), so the minimap is a legible thumbnail
 *    of the same picture the canvas shows rather than a grey smear.
 * 2. **A zoom readout that is also a control.** The percentage is a button that
 *    resets to 100% — the single most common thing anyone wants after pinching
 *    a trackpad, and previously unreachable without repeated clicking.
 * 3. **Focus-on-selected.** Fit frames the whole graph; focus frames the step
 *    you are actually working on, which is what you want on anything past a
 *    dozen nodes. Disabled, with a reason, when nothing is selected.
 *
 * It lives in its own file rather than inside `FlowCanvas` because it is
 * self-contained, has real behaviour worth testing on its own, and `FlowCanvas`
 * is already ~1400 lines.
 *
 * ** add a second cluster, and it only exists while a run does.** Follow
 * run and Jump to failure are answers to questions you can only ask about a
 * run, so on a canvas that has never been run they would be two controls that
 * do nothing.
 *
 * The run-state legend used to sit above them. It is gone: five swatches
 * naming colours the tiles already label in words ("ran just now · 4ms",
 * "skipped", the failure banner) is a key to a picture that was never in
 * cipher, and it took the top of the corner — the busiest 200px on the canvas —
 * on every run, forever, for a lesson nobody needed twice. The minimap's run
 * colours stay; they are the thing that has no words.
 */

import { MiniMap, useReactFlow, useStore } from '@xyflow/react';
import { Crosshair, Flag, Hand, LocateFixed, Maximize, SquareDashedMousePointer } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef } from 'react';

import { cn } from '../../lib/ui/utils';
import type { CanvasNode } from '../convert';
import { CANVAS_TOOLS, TOOL_HINTS, TOOL_LABELS, type CanvasTool } from './canvas-tool';
import { FLOAT_BOTTOM_CLASS, FLOAT_INSET_PX } from '../steppanel/inspector-layout';
import type { TileRunState } from '../run/run-graph';
import { KIND_TILE, tileFor } from './tiles';

/** Breathing room left above the graph when fitting or focusing, so a framed
 *  node never sits flush under the canvas's top chrome. A fixed pad, not
 *  measured insets: everything above the canvas is real layout, so the
 *  viewport's own height already excludes it. */
export const CANVAS_TOP_PAD = 20;

/** How close `fitView` gets. Matches the existing mount-time `fitView`
 *  (`maxZoom: 1`) so the button and the initial framing agree. */
const FIT_OPTIONS = { maxZoom: 1, padding: 0.18 } as const;

/** Framing *one* step: the Focus button's behaviour, exported because it is no
 *  longer only a button. Three callers now put a single step in the middle of
 *  the canvas — this control, ⌘K's "go to step", and the automatic framing when
 *  a selection opens the step panel and the workflow stops fitting beside it —
 *  and a canvas where "focus" means three slightly different framings is a
 *  canvas that feels arbitrary. The zoom cap keeps a one-step jump from filling
 *  the screen with a 72px tile; the padding leaves the neighbours visible,
 *  because "where is this step" is usually really "what is around it". */
export const FOCUS_VIEW_OPTIONS = { maxZoom: 1.2, padding: 0.4, duration: 200 } as const;

/** Minimap box. The 4:3-ish ratio is close enough to a typical canvas column
 *  that the graph doesn't sit in a letterboxed strip. */
const MINIMAP_W = 148;
const MINIMAP_H = 108;

/** The pointer modes' glyphs. Two, since `edit` was removed — a mode whose only
 *  powers were a click that opened the panel and a click that started a rename,
 *  both of which were reachable without it and both of which made a plain click
 *  do something unasked. */
const TOOL_ICONS: Readonly<Record<CanvasTool, typeof Hand>> = {
  hand: Hand,
  select: SquareDashedMousePointer,
};

const BUTTON_CLASS =
  'flex h-7 items-center justify-center rounded px-2 text-sm font-medium text-ink-2 ' +
  'transition-colors duration-micro ease-standard hover:bg-surface-2 hover:text-ink ' +
  'disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent';

export interface CanvasFurnitureProps {
  /** The selected node's id, or null. Drives Focus. */
  selectedId: string | null;
  /** How far the step panel reaches in from the right, as a CSS length — the
   *  furniture sits in the bottom-right corner of a canvas the panel now floats
   *  over, so without this the minimap and the zoom bar spend their whole lives
   *  underneath it. A length rather than a number so it can be
   *  `var(--inspector-w)`, which is `vw`-based: the offset then re-resolves on
   *  a window resize the same way the panel's own width does. */
  rightInset?: string;
  /** Hide the minimap. Always on today: an auto-hide threshold ("appears once
   *  you pass four steps") was tried and dropped — furniture that moves in and
   *  out of existence reads as instability, and nobody discovers a rule they
   *  never see fire. The prop exists for PR 8's explicit ⌘K toggle, which is a
   *  choice the user makes and therefore one they can remember. */
  showMiniMap?: boolean;
  /** A run is on screen — the live one, or the flow's last. What puts
   *  the run cluster there, and what switches the minimap from category
   *  colours to run colours. */
  hasRun?: boolean;
  /** The step executing right now, or null. What Follow run follows. */
  runningId?: string | null;
  /** Whether Follow run is on. Owned by `FlowCanvas` rather than here
   *  because switching it *off* is the important half and only the canvas
   *  hears a user pan (React Flow's `onMoveStart`) — see `onFollowRunChange`. */
  followRun?: boolean;
  onFollowRunChange?: (follow: boolean) => void;
  /** Select the step this run failed at. Absent when the run did not fail,
   *  which is also when the button is not drawn. */
  onJumpToFailure?: (() => void) | null;
  /** The pointer mode, and the way to change it.
   *
   *  These used to be their own floating cluster on the left edge, on the rule
   *  that a *posture* and an *action* should not share a strip. They are here
   *  now because the rule was reasoning about the wrong pair: hand and select
   *  decide what a drag on the canvas does, which is the same question fit,
   *  focus and zoom answer, and putting them together is what makes the corner
   *  read as "how you look at this workflow". The left edge is quieter for it. */
  tool?: CanvasTool;
  onToolChange?: (tool: CanvasTool) => void;
}

export function CanvasFurniture({
  selectedId,
  showMiniMap = true,
  rightInset = `${FLOAT_INSET_PX}px`,
  hasRun = false,
  runningId = null,
  followRun = false,
  onFollowRunChange,
  onJumpToFailure,
  tool,
  onToolChange,
}: CanvasFurnitureProps) {
  const { zoomIn, zoomOut, zoomTo, fitView } = useReactFlow();
  // Subscribe to the transform rather than polling `getZoom()` — the readout
  // has to re-render on every wheel tick, and `getZoom()` in a render body
  // would read a stale value on the first frame after a pinch.
  const zoom = useStore((state) => state.transform[2]);

  const onFit = useCallback(() => {
    void fitView({ ...FIT_OPTIONS, duration: 200 });
  }, [fitView]);

  const onFocus = useCallback(() => {
    if (!selectedId) return;
    void fitView({ nodes: [{ id: selectedId }], ...FOCUS_VIEW_OPTIONS });
  }, [fitView, selectedId]);

  /* Follow run. The frame moves once per step, when the step *changes*,
     which is what `framed` is for: without it every unrelated re-render during
     a long step would re-issue the same `fitView` and the canvas would twitch
     under a cursor that is trying to read it.

     It is deliberately the same `FOCUS_VIEW_OPTIONS` the Focus button and ⌘K
     use. "Follow the run" and "show me this step" are the same request made
     twice, and a canvas that frames a step three slightly different ways
     depending on who asked feels arbitrary.

     Switching follow off clears `framed` so switching it back on re-frames the
     step running now — the click means "catch me up", and doing nothing until
     the *next* step would look like the toggle had not worked. */
  const framed = useRef<string | null>(null);
  useEffect(() => {
    if (!followRun || !runningId) {
      framed.current = null;
      return;
    }
    if (framed.current === runningId) return;
    framed.current = runningId;
    void fitView({ nodes: [{ id: runningId }], ...FOCUS_VIEW_OPTIONS });
  }, [followRun, runningId, fitView]);

  /* The minimap's colours depend on whether a run is on screen, so the two
     painters are built per `hasRun` rather than being module constants. Memoised
     because React Flow re-renders the minimap when they change identity, and a
     new pair of functions on every parent render would repaint every node. */
  const nodeColor = useMemo(() => (hasRun ? runMiniMapColor : miniMapNodeColor), [hasRun]);
  const nodeStroke = useMemo(() => (hasRun ? runMiniMapStroke : miniMapNodeStroke), [hasRun]);

  return (
    <div
      /* `right` is inline because it is computed; the transition matches the
         panel's drawer, so the corner travels with it rather than jumping to
         its new home while the panel is still sliding in. */
      className={cn(
        'pointer-events-none absolute z-10 flex flex-col items-end gap-2',
        'transition-[right] duration-short ease-standard',
        FLOAT_BOTTOM_CLASS,
      )}
      style={{ right: rightInset }}
    >
      {showMiniMap && (
        <MiniMap
          /* Size goes through `style`, not Tailwind. React Flow reads
             `style.width`/`style.height` to compute the svg's viewBox — a
             `!w-[…]` class resizes the box but leaves the viewBox on the 200×150
             default, and the graph renders clipped and off-centre inside it.
             (Seen in the browser, not in jsdom, which computes no styles.) */
          style={{ width: MINIMAP_W, height: MINIMAP_H }}
          /* React Flow places the minimap absolutely; this one is stacked by
             the flex column above the button bar, so that is neutralised. */
          className="pointer-events-auto !relative !bottom-auto !right-auto !m-0 overflow-hidden rounded-md border border-line-2 !bg-surface"
          pannable
          zoomable
          ariaLabel="Workflow minimap"
          nodeBorderRadius={3}
          nodeColor={nodeColor}
          nodeStrokeColor={nodeStroke}
          nodeStrokeWidth={2}
          maskColor="var(--brand-soft)"
        />
      )}
      <div className="pointer-events-auto flex items-center gap-0.5 rounded-md border border-line-2 bg-surface/95 p-1 backdrop-blur">
        {/* First in the bar, because they are the only two that change what the
            *pointer* does; everything after them moves the viewport. Rendered
            only when the canvas hands them down, so the furniture still stands
            alone in a test or a read-only embed. */}
        {tool && onToolChange && (
          <>
            <span role="group" aria-label="Pointer mode" className="flex items-center gap-0.5">
              {CANVAS_TOOLS.map((candidate) => {
                const Icon = TOOL_ICONS[candidate];
                const active = candidate === tool;
                return (
                  <button
                    key={candidate}
                    type="button"
                    data-testid={`canvas-tool-${candidate}`}
                    aria-label={TOOL_LABELS[candidate]}
                    aria-pressed={active}
                    title={TOOL_HINTS[candidate]}
                    onClick={() => onToolChange(candidate)}
                    className={cn(
                      BUTTON_CLASS,
                      active && 'bg-ink text-ink-inv hover:bg-ink hover:text-ink-inv',
                    )}
                  >
                    <Icon className="h-4 w-4" aria-hidden />
                  </button>
                );
              })}
            </span>
            <span aria-hidden className="mx-0.5 h-4 w-px bg-line-2" />
          </>
        )}
        <button type="button" aria-label="Zoom out" title="Zoom out" className={BUTTON_CLASS} onClick={() => zoomOut()}>
          −
        </button>
        <button
          type="button"
          title="Reset zoom to 100%"
          className={`${BUTTON_CLASS} min-w-11 tabular-nums`}
          onClick={() => zoomTo(1, { duration: 160 })}
        >
          {Math.round(zoom * 100)}%
        </button>
        <button type="button" aria-label="Zoom in" title="Zoom in" className={BUTTON_CLASS} onClick={() => zoomIn()}>
          +
        </button>
        <span aria-hidden className="mx-0.5 h-4 w-px bg-line-2" />
        <button
          type="button"
          aria-label="Fit"
          title="Fit the whole workflow in view"
          className={BUTTON_CLASS}
          onClick={onFit}
        >
          <Maximize className="h-4 w-4" aria-hidden />
        </button>
        <button
          type="button"
          aria-label="Focus"
          title={selectedId ? 'Centre the selected step' : 'Select a step to focus it'}
          disabled={!selectedId}
          className={BUTTON_CLASS}
          onClick={onFocus}
        >
          <Crosshair className="h-4 w-4" aria-hidden />
        </button>
        {/* The run controls join the same bar rather than opening a second
            one — they are viewport controls too, and a canvas that grows a new
            floating cluster the first time you press Run has moved its
            furniture on you at the worst moment. */}
        {hasRun && (
          <>
            <span aria-hidden className="mx-0.5 h-4 w-px bg-line-2" />
            <button
              type="button"
              aria-label="Follow run"
              aria-pressed={followRun}
              title={
                followRun
                  ? 'Following the run — panning the canvas turns this off'
                  : 'Keep the running step in view'
              }
              className={cn(BUTTON_CLASS, followRun && 'bg-running-soft text-running-ink')}
              onClick={() => onFollowRunChange?.(!followRun)}
            >
              <LocateFixed className="h-4 w-4" aria-hidden />
            </button>
            {onJumpToFailure && (
              <button
                type="button"
                aria-label="Jump to failure"
                title="Select the step this run failed at"
                className={cn(BUTTON_CLASS, 'text-danger-ink hover:bg-danger-soft')}
                onClick={onJumpToFailure}
              >
                <Flag className="h-4 w-4" aria-hidden />
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
}

/** Category wash for the minimap body — the tile's own, so a thumbnail dot is
 *  the colour of the tile it stands for. Member nodes (crew) carry no manifest,
 *  and neither does a node whose type isn't registered; both fall through to the
 *  `ai_sub` tile rather than to a hand-written token, which is what keeps the
 *  fallback inside the same system as everything else here. */
function miniMapNodeColor(node: { data?: unknown }): string {
  const manifest = (node.data as CanvasNode['data'] | undefined)?.manifest;
  return manifest ? tileFor(manifest).soft : KIND_TILE.ai_sub.soft;
}

/** Category ink as the outline — at minimap scale a 148px-wide thumbnail is
 *  mostly outline, so the stroke is what actually carries the colour. */
function miniMapNodeStroke(node: { data?: unknown }): string {
  const manifest = (node.data as CanvasNode['data'] | undefined)?.manifest;
  return manifest ? tileFor(manifest).ink : KIND_TILE.ai_sub.ink;
}

/**
 * The same tiles, painted by what the run did to them.
 *
 * The category colours answer "what kind of step is that", which is a question
 * you ask while building. During and after a run the question changes to "where
 * did it get to, and where did it stop", and on a graph too large to fit the
 * minimap is the only place either is answerable at a glance — the canvas
 * itself is showing you six of forty nodes.
 *
 * `queued` and `idle` stay neutral rather than taking a colour: at 148px a
 * fifth hue is noise, and "nothing has happened here" is exactly what an
 * uncoloured mark says. `skipped` fades instead of colouring, the same move the
 * tile makes (`STATE_CLASS`), because a branch not taken must recede rather
 * than compete with the one that was.
 */
const RUN_MINIMAP: Record<TileRunState, { fill: string; stroke: string }> = {
  running: { fill: 'var(--running-soft)', stroke: 'var(--running)' },
  // Warn is the fifth hue this comment argues against, and it earns the
  // exception — a run stopped at a gate is the one state a reader must be able
  // to find on a minimap of forty tiles.
  waiting: { fill: 'var(--warn-soft)', stroke: 'var(--warn)' },
  succeeded: { fill: 'var(--good-soft)', stroke: 'var(--good)' },
  failed: { fill: 'var(--danger-soft)', stroke: 'var(--danger)' },
  skipped: {
    fill: 'color-mix(in srgb, var(--ink-3) 12%, transparent)',
    stroke: 'color-mix(in srgb, var(--ink-3) 40%, transparent)',
  },
  queued: { fill: 'var(--neutral-soft)', stroke: 'var(--line-2)' },
  idle: { fill: 'var(--neutral-soft)', stroke: 'var(--line-2)' },
};

/** The run state a minimap node draws in. Nodes with no `runState` at all —
 *  crew members, a node added since the run — read as `idle`, which is the
 *  honest answer: this run has nothing to say about them. */
function runStateOf(node: { data?: unknown }): TileRunState {
  return (node.data as CanvasNode['data'] | undefined)?.runState ?? 'idle';
}

function runMiniMapColor(node: { data?: unknown }): string {
  return RUN_MINIMAP[runStateOf(node)].fill;
}

function runMiniMapStroke(node: { data?: unknown }): string {
  return RUN_MINIMAP[runStateOf(node)].stroke;
}

