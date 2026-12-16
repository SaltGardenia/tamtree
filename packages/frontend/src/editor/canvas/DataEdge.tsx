/**
 * The connection between two steps.
 *
 * Until now edges were React Flow's default: a bezier hairline in
 * `--line-2`, no arrowhead, no label, and no idea a run was happening.
 * Four things change.
 *
 * 1. **Orthogonal routing, with an arrowhead.** `getSmoothStepPath` at a 12px
 *    corner radius, and a filled triangle at the target — both straight off
 *    `tamtreecanvas.html`, whose every path is `H … Q … V … Q … H` with a
 *    12-unit corner and a 7×9 `.ehead` polygon at its end.
 *
 *    This reverses, which had itself reversed the original orthogonal
 *    routing in favour of `getBezierPath` on the strength of an older mock
 *    ("Workflow Canvas 03") plus an argument that small round tiles joined by
 *    right angles read as a circuit board. The current prototype settles it
 *    the other way, and the argument turned out to be about *weight* rather
 *    than about angles: at 2.5px in the old near-white grey, the right angles
 *    were the only thing left carrying the drawing. At the prototype's slate
 *    as a diagram. Curves also lost something concrete that the arrowhead had
 *    been covering for — two edges converging on one tile from above and below
 *    arrive as mirrored arcs, and which port each landed on is genuinely
 *    ambiguous until you follow one back.
 *
 *    The arrowhead is `markerUnits="userSpaceOnUse"`, so it stays 7×9 whatever
 *    the stroke weight is doing. The stroke-scaled default grew the head every
 *    time an edge went hot, which read as the arrow lunging at the tile.
 * 2. **A name.** The source port's name renders on the edge when it isn't the
 *    default `main`, so an If's two branches say `true` and `false` on the
 *    canvas rather than only in the inspector.
 * 3. **Run state.** A traversed edge darkens; the edge feeding the step that is
 *    running right now carries a dash-flow animation. That is the whole "watch
 *    it run" story — you follow the moving line. Edge run state grows the vocabulary from
 *    four states to six and hangs a measured item count off each — see `STROKE`
 *    for what split and why.
 *
 * State comes in through `data` (set in `FlowCanvas`, decided by
 * `run-graph.ts`), never derived here: one place decides what a run means, and
 * both the edges and the tiles read it.
 *
 * 4. **A place to put the next step.** Hovering a data connection thickens it
 *    and offers a "+" at its midpoint; clicking it opens the step picker in
 *    insert mode. This is the reason edges became a component at all rather
 *    than a `defaultEdgeOptions` style. The decision about *which* edges can
 *    host one, and what the click then does to the graph, is in
 *    `edge-insert.ts` — this file only draws it.
 *
 * Colour note (closed 2026-08-17): the long-running tension between the mock's
 * idle edge grey and the 3:1 `tokens.css` verifies for is over — the current
 * prototype's `--edge` is a slate that clears it comfortably, so fidelity and
 * contrast now want the same value. See `tokens.css`'s edge block.
 */

import { QueryClientContext, useQuery } from '@tanstack/react-query';
import { useContext, useEffect, useMemo, useState } from 'react';
import { BaseEdge, EdgeLabelRenderer, getSmoothStepPath, type EdgeProps } from '@xyflow/react';

import { getStepContract } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import { useCanvasActions } from './canvas-actions';
import { useEdgeInsert } from './edge-insert';
import { laneLabelAnchor, laneStepPosition, type ConvergeLane } from './edge-lanes';
import type { EdgeRunState } from '../run/run-graph';

export interface DataEdgeData {
  runState?: EdgeRunState;
  /** How many items came down this port's `ports`. `undefined` is
   *  unmeasured (an earlier run) and draws no pill; `0` is a measured nothing and
   *  does — "0 items" beside a dashed line is the clearest statement a canvas
   *  can make about a branch that was not taken. */
  count?: number;
  /** The source port's name, when it isn't `main`. Rendered as a chip. */
  portLabel?: string;
  /** A step may be spliced into this connection (`isInsertableEdge`, plus the
   *  canvas being editable at all). Decided in `FlowCanvas`, never here. */
  insertable?: boolean;
  /** This edge was just drawn by a splice — reveal it rather than blinking it
   *  into place. Set by `spliceEdges`; the animation runs once. */
  entering?: boolean;
  /** A pending composer proposal would draw this connection (`added`, a
   *  ghost edge that is not in the canvas's edge state at all) or remove it
   *  (`removed`, a real edge marked). Pre-empts `runState` for the stroke —
   *  what a connection *will* be is the question on screen while a proposal is
   *  up — and takes brand, the one colour the Composer speaks in. */
  proposed?: 'added' | 'removed';
  /** Which of the edges landing on this input handle this one is, when it is
   *  not the only one. Decided in `FlowCanvas` — an edge cannot see its
   *  siblings — and it moves both the bend and the chips (`edge-lanes.ts`). */
  lane?: ConvergeLane;
  [key: string]: unknown;
}

/** Stroke, weight and opacity per state, from `--edge-w*`. There is no fourth
 *  column for the arrowhead: the prototype's head is one fixed 7×9 triangle
 *  that only ever changes *colour*, and it takes that colour from this map's
 *  `color` like everything else on the edge does.
 *
 *   grows this from four states to six, and the two that split are the point:
 *  `untaken` used to mean both "the source chose the other branch" and "nothing
 *  ever got here", drawn identically. They are now `skipped` and `blocked`, and
 *  they fade by different amounts because they are different sentences — a
 *  skipped edge is a decision the flow made and stays legible enough to read
 *  the `0 items` on it, a blocked one is collateral and recedes furthest.
 *
 *  **`taken` is neutral, not green** (2026-08-23, owner's call). It was green
 *  on the argument that it is the only state backed by a measurement, and that
 *  following the green is how you read where the data went on a canvas with
 *  three branches. The run detail design disagrees and it is the surface that
 *  makes the case: `.medge .ln.good` is `--line-2` with a `--line-strong` head
 *  and `.medge .pill.good` is a plain `--surface` chip, because on a *finished*
 *  run nearly every edge is taken — so green marks nothing and only makes the
 *  failed branch compete with forty successes to be found. The same argument
 *  the corner badge already makes: success is marked, not shouted.
 *
 *  What still says "the data went this way" is the part that was never colour:
 *  `taken` keeps `--edge-w-done`'s heavier stroke and a solid line, against the
 *  dashed and faded `skipped`/`blocked`, and it is the only state that prints a
 *  measured count on the line.
 *
 *  It shares its paint with `done` — the same claim without a count behind it —
 *  and the two stay separate entries because they are separate sentences, and
 *  the next thing that wants to tell them apart should find the seam already
 *  cut. */
const STROKE: Record<EdgeRunState, { color: string; width: string; opacity: number }> = {
  idle: { color: 'var(--edge)', width: 'var(--edge-w)', opacity: 1 },
  hot: { color: 'var(--running)', width: 'var(--edge-w-hot)', opacity: 1 },
  taken: { color: 'var(--edge-done)', width: 'var(--edge-w-done)', opacity: 1 },
  done: { color: 'var(--edge-done)', width: 'var(--edge-w-done)', opacity: 1 },
  skipped: { color: 'var(--edge)', width: 'var(--edge-w)', opacity: 0.4 },
  blocked: { color: 'var(--edge)', width: 'var(--edge-w)', opacity: 0.22 },
};

/** The two states that draw a dashed line rather than a solid one. Dashing is
 *  the part that survives being colour-blind, printed, or zoomed to where every
 *  edge is a hairline — the opacity above is the refinement, not the signal. */
const DASHED: ReadonlySet<EdgeRunState> = new Set<EdgeRunState>(['skipped', 'blocked']);

/** The two, in the same shape as `STROKE` so the proposal and the run states
 *  are drawn by one mechanism. Both dash — a proposed connection is exactly as
 *  hypothetical as a skipped one, and dashing is the part of that signal that
 *  survives colour-blindness and a zoomed-out canvas. */
const PROPOSED_STROKE: Record<'added' | 'removed', { color: string; width: string; opacity: number }> = {
  /* `--compose`, the same violet the ghost tiles this edge runs between are
     drawn in. It was `--brand`, which meant a proposed connection and a
     *selected* one were the same colour — see `color` below, where selection
     still claims brand. */
  added: { color: 'var(--compose)', width: 'var(--edge-w-done)', opacity: 0.85 },
  removed: { color: 'var(--danger)', width: 'var(--edge-w)', opacity: 0.6 },
};

/** The port and count chips, adopting the edge's state. Literal class names,
 *  not assembled strings — Tailwind's scanner only sees classes written as
 *  text (same constraint as `tiles.ts`). */
const CHIP: Record<EdgeRunState, string> = {
  idle: 'border-line-2 bg-surface text-ink-2',
  hot: 'border-running bg-running-soft text-running-ink',
  taken: 'border-line-2 bg-surface text-ink-2',
  done: 'border-line-2 bg-surface text-ink-2',
  skipped: 'border-line-2 bg-surface text-ink-3',
  blocked: 'border-line-2 bg-surface text-ink-3',
};

/** The hit area for hovering a connection. React Flow's default is 20; a
 *  connection is a 2px line that people aim at with a mouse, and 20 is a near
 *  miss often enough to feel broken. 24 is forgiving without two parallel
 *  edges one slot apart fighting over the pointer. */
const INTERACTION_WIDTH = 24;

export function DataEdge({
  id,
  source,
  target,
  sourceHandleId,
  targetHandleId,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  data,
  selected,
  style,
}: EdgeProps) {
  /* Two flags, not one. The "+" sits in the label layer, which is *above* the
     edge svg, so moving the pointer from the line onto the pill fires the
     line's mouseleave — one shared flag would drop to false and the pill would
     vanish under the cursor that was reaching for it. Each surface owns its
     own, and the affordance is up while either is true. */
  const [overPath, setOverPath] = useState(false);
  const [overPill, setOverPill] = useState(false);
  const requestInsert = useEdgeInsert();
  const edgeData = data as DataEdgeData | undefined;
  // Armed by the first hover, then kept.
  const [shapeWanted, setShapeWanted] = useState(false);
  useEffect(() => {
    if (overPath || overPill) setShapeWanted(true);
  }, [overPath, overPill]);
  const queryClient = useContext(QueryClientContext);
  /* Several connections into one input. They have to meet — but not halfway
     across, and not on top of each other's labels. See `edge-lanes.ts`;
     `undefined`/`null` here is the overwhelmingly common case of an edge that
     converges with nothing, and it draws exactly as it always did. */
  const lane = edgeData?.lane;
  const stepPosition = laneStepPosition(lane, sourceX, targetX);
  const laneAnchor = laneLabelAnchor(lane, sourceX, sourceY, targetX);
  const [path, autoLabelX, autoLabelY] = getSmoothStepPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
    /* 12, the prototype's own corner: every one of its paths turns with
       `Q` over 12 units. Wide enough that the turn reads as drawn rather
       than as a mitre artefact, tight enough that two edges a slot apart
       still turn independently instead of merging into one curve. */
    borderRadius: 12,
    ...(stepPosition !== undefined ? { stepPosition } : {}),
  });
  const labelX = laneAnchor?.x ?? autoLabelX;
  const labelY = laneAnchor?.y ?? autoLabelY;

  const state = edgeData?.runState ?? 'idle';
  const proposed = edgeData?.proposed;
  const portLabel = edgeData?.portLabel;
  const count = edgeData?.count;
  const insertable = Boolean(edgeData?.insertable) && requestInsert !== null;
  const entering = Boolean(edgeData?.entering) && state !== 'hot';
  /* "Hot" = the pointer is on this connection and something can be done with
     it. It is the same weight the live-run edge uses, on purpose: both mean
     "this line is the one that matters right now". */
  const hot = insertable && (overPath || overPill);
  const tone = proposed ? PROPOSED_STROKE[proposed] : STROKE[state];
  const color = selected || hot ? 'var(--brand)' : tone.color;
  const width = hot ? 'var(--edge-w-hot)' : tone.width;
  /* A pill only where there is a measurement. `undefined` is an earlier run
     and says nothing; `0` is a measured nothing and is the most useful count on
     the canvas. `blocked` is the one state that suppresses it — its count comes
     from a source that never finished, so there is no number to trust. */
  const showCount = count !== undefined && state !== 'blocked';
  /* One marker per edge rather than a shared `<defs>`: the head is filled with
     *this* edge's colour, which changes per state and again on hover, and a
     shared def would have to live inside React Flow's own edge `<svg>`, which
     it does not expose. */
  const markerId = `tamtree-arrow-${id}`;

  return (
    <g
      /* On the group, not the visible path: the hover has to be armed by the
         fat invisible interaction path `BaseEdge` draws beside it, which is
         the whole reason a 2px line is hoverable at all. */
      onMouseEnter={() => setOverPath(true)}
      onMouseLeave={() => setOverPath(false)}
    >
      {/* The group's native tooltip says what travels here. */}
      {shapeWanted && queryClient && <EdgeShapeTitle source={source} port={sourceHandleId} />}
      <defs>
        {/* The prototype's `.ehead`: a filled 7×9 triangle, tip on the target
            port. `userSpaceOnUse` pins that size — the SVG default scales a
            marker by the stroke width, which grew the head every time an edge
            went hot and read as the arrow lunging at the tile. `auto` orients
            it along the path's final segment, which after `getSmoothStepPath`
            is always the axis the port faces. */}
        <marker
          id={markerId}
          viewBox="0 0 7 9"
          refX="7"
          refY="4.5"
          markerWidth="7"
          markerHeight="9"
          markerUnits="userSpaceOnUse"
          orient="auto"
        >
          <path d="M0,0 L7,4.5 L0,9 Z" fill={color} />
        </marker>
      </defs>
      <BaseEdge
        id={id}
        path={path}
        markerEnd={`url(#${markerId})`}
        interactionWidth={INTERACTION_WIDTH}
        /* `pathLength` normalises the dash reveal: without it the dash array
           would have to know how long this particular path is. Only set while
           revealing — it would also rescale the run's dash-flow pattern. */
        {...(entering ? { pathLength: 1 } : {})}
        className={cn(
          state === 'hot' && 'tamtree-edge-flowing',
          entering && 'tamtree-edge-entering',
        )}
        style={{
          ...style,
          stroke: color,
          strokeWidth: width,
          strokeLinecap: 'round',
          /* Not applied while `entering`: that animation owns the dash array to
             reveal the path, and a second `strokeDasharray` here would fight
             it. A spliced edge is never `skipped` or `blocked` anyway — it was
             drawn a frame ago. */
          ...((proposed || DASHED.has(state)) && !entering
            ? { strokeDasharray: '6 5' }
            : {}),
          opacity: tone.opacity,
          transition:
            'stroke var(--motion-duration-micro) var(--motion-easing-standard),' +
            'stroke-width var(--motion-duration-micro) var(--motion-easing-standard),' +
            'opacity var(--motion-duration-short) var(--motion-easing-standard)',
        }}
      />
      {(portLabel || showCount || insertable) && (
        <EdgeLabelRenderer>
          {/* One anchor at the path midpoint holding all three; the chips name
              the port and its count at rest, the "+" replaces them on hover.
              Stacking them beats offsetting one, which would put the
              affordance somewhere different depending on whether the edge
              happened to be labelled. */}
          <div
            className="nodrag nopan pointer-events-none absolute flex items-center gap-1"
            style={{ transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)` }}
          >
            {portLabel && (
              <span
                className={cn(
                  /* The mock's chip geometry — radius 8 (not a pill),
                     9px/2px padding, 11px/600 text, a soft drop shadow.
                     The colour is no longer always `--line-2`/`--ink-2`.
                     A chip that stays neutral on a skipped branch reads as the
                     one confident thing on a dimmed line, and an If's `true`
                     and `false` were being told apart by position alone. The
                     chip now adopts the edge's own state, which is what makes
                     "this branch, not that one" legible without tracing the
                     line back to its source. */
                  'block rounded-btn border px-[9px] py-[2px] text-xs font-semibold tracking-[0.01em]',
                  CHIP[state],
                  'shadow-[0_2px_6px_-3px_rgba(17,24,39,.2)]',
                  'transition-opacity duration-micro ease-standard',
                  hot && 'opacity-0',
                )}
              >
                {portLabel}
              </span>
            )}
            {showCount && (
              <span
                /* Not `role="status"`: a canvas of these announcing themselves
                   as each step completes would talk over the run chip, which
                   is the surface that actually narrates a run. The count is
                   still reachable — it is text, in reading order, beside the
                   port it belongs to. */
                className={cn(
                  'block rounded-btn border px-[7px] py-[2px] text-xs font-semibold tabular-nums',
                  CHIP[state],
                  'shadow-[0_2px_6px_-3px_rgba(17,24,39,.2)]',
                  'transition-opacity duration-micro ease-standard',
                  hot && 'opacity-0',
                )}
              >
                {count === 1 ? '1 item' : `${count} items`}
              </span>
            )}
            {insertable && (
              <button
                type="button"
                aria-label={`Insert a step between ${source} and ${target}`}
                title="Insert a step here"
                onMouseEnter={() => setOverPill(true)}
                onMouseLeave={() => setOverPill(false)}
                onClick={(event) => {
                  event.stopPropagation();
                  requestInsert?.({
                    edgeId: id,
                    source,
                    sourcePort: portName(sourceHandleId, 'out-'),
                    target,
                    targetPort: portName(targetHandleId, 'in-'),
                  });
                }}
                className={cn(
                  /* 28px (was 24), white with an accent-tinted outline
                     and glyph (was a filled brand circle) — the mock's own
                     insert button. `tamtree-insert-pop` plays once each time
                     the button turns hot, mirroring the mock's `wfpop`
                     overshoot. */
                  'absolute left-1/2 top-1/2 flex size-7 -translate-x-1/2 -translate-y-1/2 items-center justify-center',
                  'rounded-full border-[1.5px] border-[color-mix(in_srgb,var(--brand)_25%,transparent)]',
                  'bg-surface text-lg font-semibold leading-none text-brand',
                  'shadow-[0_6px_16px_-6px_rgba(var(--brand-rgb),.5)]',
                  'transition-[opacity,transform] duration-micro ease-enter',
                  /* Invisible *and* inert at rest: a 28px live target at every
                     edge midpoint would eat blank-canvas clicks (which is how
                     the inspector's empty state is reached).: gains the
                     mock's continuous pulse ring while hot, alongside the
                     one-shot entrance — `tamtree-insert-pop` plays once and
                     finishes, `tamtree-insert-hot-ring` keeps going for as
                     long as the button stays hot. */
                  hot
                    ? 'pointer-events-auto scale-100 opacity-100 tamtree-insert-pop tamtree-insert-hot-ring'
                    : 'pointer-events-none scale-50 opacity-0',
                )}
              >
                <span aria-hidden className="-mt-px">
                  +
                </span>
              </button>
            )}
          </div>
        </EdgeLabelRenderer>
      )}
    </g>
  );
}

/** `out-main` → `main`. React Flow reports the handle id; the graph speaks in
 *  port names. Mirrors `handlePort` in `convert.ts`. */
function portName(handle: string | null | undefined, prefix: string): string {
  if (!handle) return 'main';
  return handle.startsWith(prefix) ? handle.slice(prefix.length) : handle;
}

export const EDGE_TYPES = { data: DataEdge };


/** What travels along an edge — the source step's output
 *  fields on this port, with drift flagged — fetched only once the edge has
 *  been hovered, so a large flow costs nothing until someone looks. Drawn as
 *  the edge group's SVG `<title>`, its native tooltip. */
function EdgeShapeTitle({ source, port }: { source: string; port: string | null | undefined }) {
  const { flowId, runId } = useCanvasActions();
  const contract = useQuery({
    queryKey: ['step-contract', flowId, source, port ?? 'main', runId ?? null],
    queryFn: () =>
      getStepContract(flowId!, source, {
        ...(port && port !== 'main' ? { port } : {}),
        ...(runId ? { runId } : {}),
      }),
    enabled: Boolean(flowId),
    staleTime: 30_000,
  });
  const text = useMemo(() => {
    const data = contract.data;
    if (!data) return null;
    const fields = (data.fields ?? []).map((field) => `${field.name}: ${field.type}`);
    const shown =
      fields.slice(0, 12).join(', ') + (fields.length > 12 ? `, +${fields.length - 12} more` : '');
    const drift = (data.drift ?? []).length;
    return [
      fields.length > 0 ? `Carries ${shown}` : 'Nothing known about what this carries yet',
      drift > 0
        ? `⚠ ${drift} field${drift === 1 ? '' : 's'} drifted from what the step declares`
        : null,
    ]
      .filter(Boolean)
      .join('\n');
  }, [contract.data]);
  return text ? <title data-testid="edge-shape">{text}</title> : null;
}
