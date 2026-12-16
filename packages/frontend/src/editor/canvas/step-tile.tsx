/**
 * **The step, as both surfaces draw it** — the 60px square, the label hung
 * under it, and the ports its connections land on.
 *
 * This module exists because the rule kept being half-applied. The rule
 * is that a run surface must derive its steps
 * from the editor's or it forks the canvas's vocabulary, and three times now
 * the fork has been closed one layer at a time: the *colour* was shared while
 * the map drew a 168px horizontal card; the *tile* was shared while the map
 * drew its own bezier connectors; the *connector* was shared while the map
 * still anchored every edge to one handle in the middle of the node, so a
 * branching step's two outputs left from the same pixel and read as one line
 * that split later.
 *
 * Sharing constants is what allowed that. `TILE_SIZE` and `STATE_CLASS` being
 * importable means two components can *agree*; it does not stop them being two
 * components, and a change to one still has to be remembered into the other.
 * What is here is the drawing itself, so there is nothing left to remember:
 *
 * - `StepTile` — the square. Geometry, the state border, the category wash and
 *   the glyph. Callers pass their own corner badges as children.
 * - `StepTileLabel` — the block below it: where it sits, how wide it may be,
 *   and the fact that it is out of the box React Flow measures.
 * - `PortHandle` — one handle per port, at the offset the canvas puts it, so
 *   the same connection lands on the same pixel on both surfaces.
 *
 * **What is deliberately *not* here** is everything an editor has and a
 * picture of a finished run does not: the hover toolbar, the trailing `+`, the
 * lint and pin badges, the Composer's proposal marks, the child-flow stack.
 * Pushing those in behind flags would make one component that is mostly
 * disabled on one of its two callers, which is a worse kind of shared than two
 * components with a shared middle.
 *
 * ## Why the handles are the interesting part
 *
 * React Flow anchors a handle to the **node box**, and it positions each one by
 * `offsetPercent` — `1/(n+1)`, `2/(n+1)`, … down the edge — so a step with two
 * outputs puts them a third and two thirds of the way down its right side.
 * That spread is the whole reason a gate's `approved` and `rejected` read as
 * two decisions rather than one line that forks: they never share a pixel. A
 * surface that draws a single anonymous handle per side gets the merge for
 * free, and it is invisible until the edges gain arrowheads.
 */

import { Handle, Position, useConnection } from '@xyflow/react';
import type { CSSProperties, ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';
import { NodeIcon } from './node-icons';
import { DATA_PORT_TYPES, PORT_COLORS } from './ports';
import {
  PANEL_TILE_ICON_SIZE,
  PANEL_TILE_RADIUS,
  PANEL_TILE_SIZE,
  ROW_TILE_ICON_SIZE,
  ROW_TILE_RADIUS,
  ROW_TILE_SIZE,
  STATE_CLASS,
  TILE_ICON_SIZE,
  TILE_RADIUS,
  TILE_SIZE,
  tileWash,
  type TileState,
} from './tiles';

/**
 * The three sizes a step square is drawn at, and the only thing that differs
 * between them.
 *
 * `tile` is the canvas and the run map — the box React Flow measures, so it is
 * also the one whose caller sizes the *node* rather than the square.
 * `panel` is the inspector header. `row` is the head of the run detail pane, on
 * `/runs/:id` and in the editor's run drawer alike.
 *
 * A radius is not a linear function of a size (18px on 72 is a squircle; 18px
 * on 56 is a lozenge), which is why each is a judged triple rather than a scale
 * factor — the reasoning `PANEL_TILE_*` already carried, now with somewhere to
 * put the third one.
 */
export const STEP_TILE_SIZES = {
  tile: { box: TILE_SIZE, radius: TILE_RADIUS, icon: TILE_ICON_SIZE },
  panel: { box: PANEL_TILE_SIZE, radius: PANEL_TILE_RADIUS, icon: PANEL_TILE_ICON_SIZE },
  row: { box: ROW_TILE_SIZE, radius: ROW_TILE_RADIUS, icon: ROW_TILE_ICON_SIZE },
} as const;

export type StepTileSize = keyof typeof STEP_TILE_SIZES;
import type { NodeManifest, PortSpec } from '../types';

/** What a tile needs of a manifest, which is exactly what `NodeIcon` needs. */
type NodeIconManifest = Pick<NodeManifest, 'category' | 'kind'> & Partial<Pick<NodeManifest, 'icon'>>;

/** Where the `index`-th of `count` handles sits along its edge. `1/(n+1)`
 *  rather than `i/n`, so a single port lands at the middle rather than at a
 *  corner, and n ports are evenly spread with a margin at both ends. */
export function offsetPercent(index: number, count: number): string {
  return `${((index + 1) / (count + 1)) * 100}%`;
}

/**
 * The tile square.
 *
 * `h-full w-full` rather than an explicit size: **both callers size their node
 * box to `TILE_SIZE` and hang everything else off it absolutely**, because
 * React Flow measures the node element to place its handles — a box sized to
 * anything wider puts the ports out in the whitespace beside the step, and
 * every edge stops short of the tile it points at.
 */
export function StepTile({
  as: Tag = 'div',
  state,
  ink,
  type,
  manifest,
  className,
  style,
  children,
  title,
  decorative,
  dataState,
  dataProposed,
  size = 'tile',
  ground,
}: {
  /** `span` where the tile is inside a `<button>` — a `<div>` there is not
   *  phrasing content and the browser reparents it. */
  as?: 'div' | 'span';
  state: TileState;
  /** The category's one colour (`tileFor(manifest).ink`). Everything visible
   *  about the tile's paint is derived from it — see `tiles.ts`. Absent for a
   *  step whose manifest has not loaded, which draws untinted rather than
   *  guessing a hue. */
  ink?: string;
  type: string;
  /* The same shape `NodeIcon` takes, not the full manifest: this only ever
     forwards it, and requiring the whole record made a caller holding a
     `ManifestLookup` result cast a truth into a lie to pass it. */
  manifest?: NodeIconManifest;
  className?: string;
  style?: CSSProperties;
  /** Corner badges. Each surface has its own set and its own rules about
   *  which corner is spoken for. */
  children?: ReactNode;
  title?: string;
  /** The map's tile is inside a `<button>` whose `aria-label` already says the
   *  step's name and state, so the drawing itself announces nothing. */
  decorative?: boolean;
  /** The canvas's test and CSS hooks. Spelled as props rather than spread from
   *  a rest object, so a typo is a type error. */
  dataState?: string;
  dataProposed?: string;
  /**
   * Which of `STEP_TILE_SIZES` to draw at. `tile` — the canvas and the run map —
   * is the default and the only one whose caller sizes the node box itself
   * (React Flow measures it, so the square fills its parent at `h-full w-full`).
   * The other two are drawn at their own dimensions.
   */
  size?: StepTileSize;
  /**
   * Draw on the surface instead of the category wash.
   *
   * One caller wants this and its reason is local: the inspector header's tile
   * sits *on* a washed band of its own category, and a wash on a wash has no
   * edge. Everywhere else the wash is the point.
   */
  ground?: 'surface';
}) {
  const dims = STEP_TILE_SIZES[size];
  return (
    <Tag
      data-state={dataState}
      data-proposed={dataProposed}
      title={title}
      aria-hidden={decorative || undefined}
      className={cn(
        'relative flex items-center justify-center border-solid',
        /* `tile` fills the node box React Flow measured; the other two are their
           own size, because nothing has measured a box for them. */
        size === 'tile'
          ? /* The lift belongs to the sizes you point at — a canvas node and a
               run-map card, both of which the prototypes lift on hover. */
            'h-full w-full hover:-translate-y-0.5 hover:shadow-[0_8px_18px_-10px_rgba(17,24,39,.26)]'
          : 'shrink-0',
        'transition-[transform,box-shadow,border-color,border-width] duration-short ease-standard',
        STATE_CLASS[state],
        className,
      )}
      style={{
        borderRadius: dims.radius,
        ...(size === 'tile' ? {} : { width: dims.box, height: dims.box }),
        ...(ink && ground !== 'surface' ? { background: tileWash(ink) } : {}),
        ...(ground === 'surface' ? { background: 'var(--surface)' } : {}),
        /* Also what idle's `border-current`/`currentColor` ring resolves
           against — see `STATE_CLASS`. */
        color: ink,
        ...style,
      }}
    >
      <NodeIcon type={type} manifest={manifest} size={dims.icon} />
      {children}
    </Tag>
  );
}

/**
 * The block under the tile — the name, and whatever each surface puts with it.
 *
 * Absolutely positioned off the tile's bottom edge, for the reason in the
 * module header: it must contribute nothing to the box React Flow measures, or
 * a long name would move where this step's connections land.
 */
export function StepTileLabel({
  as: Tag = 'div',
  className,
  children,
}: {
  /** `span` where the label is inside a `<button>` — the run map's whole node
   *  is one, so that a step can be picked with a click and named to a screen
   *  reader in one element. */
  as?: 'div' | 'span';
  className?: string;
  children: ReactNode;
}) {
  return (
    <Tag
      className={cn(
        'absolute left-1/2 flex max-w-[150px] -translate-x-1/2 flex-col items-center gap-[2px]',
        className,
      )}
      style={{ top: TILE_SIZE + 10 }}
    >
      {children}
    </Tag>
  );
}

/**
 * One port, drawn where the canvas draws it.
 *
 * Data ports (`main`/`error`) enter left and leave right; `ai_*` cluster ports
 * enter at the bottom and leave from the top. Accents from `PORT_COLORS`.
 *
 * Used by `TamtreeNode`, by `SubflowGroupNode` — an expanded step keeps its id
 * and its ports, which is what lets the frame inherit every edge without a
 * connection being rewritten — and by the run map, so a branch leaves the same
 * pixel on a picture of the run as it does on the canvas.
 */
export function PortHandle({
  port,
  index,
  count,
  direction,
  labeled,
  ink,
  /** The run map's ports are anchors, not controls: nothing can be dragged
   *  from them and nothing can land on them, so they never resolve on hover
   *  and never light up mid-connection. */
  decorative = false,
}: {
  port: PortSpec;
  index: number;
  count: number;
  direction: 'in' | 'out';
  labeled: boolean;
  /** The tile's category ink, for the "out" border rule below. Omitted
   *  by `SubflowGroupNode` (a frame, not a tile) — its ports just keep the
   *  neutral `PORT_COLORS.main` they always had. */
  ink?: string;
  decorative?: boolean;
}) {
  /* A boolean selector, not the whole connection object: this subscribes every
     port on the canvas, and anything finer-grained would re-render all of them
     on every pointer move of a drag. */
  const connecting = useConnection((c) => c.inProgress);
  const isData = DATA_PORT_TYPES.has(port.type);
  const position = isData
    ? direction === 'in'
      ? Position.Left
      : Position.Right
    : direction === 'in'
      ? Position.Bottom
      : Position.Top;
  const offset = offsetPercent(index, count);
  const placement =
    position === Position.Left || position === Position.Right
      ? { top: offset }
      : { left: offset };
  /* 11×11 (was 10). The *in* border keeps `PORT_COLORS.main`, which
     It moved onto the mock's own literal in-port grey (`--port-in`, was
     `--ink-3` — see `ports.ts`).
     The *out* border on a data port takes the category ink instead — a new
     rule the mock introduces — so the port you leave from reads as "this
     step", not as a generic data-port grey. `error`/`ai_*` ports keep their
     own semantic colour (danger red, brand) in both directions; that
     distinction predates the mock and isn't something it covers. */
  const borderColor = direction === 'out' && port.type === 'main' && ink ? ink : PORT_COLORS[port.type];
  /* Flush, not standing off. The port used to sit 10.5px clear of the tile on
     an earlier mock's advice, which put a visible dot in the gap and started
     every connection from *it* rather than from the step: a tile, a floating
     circle, and then a line. `tamtreecanvas.html` draws no port at all and
     every path leaves the tile's own edge (`M112,242` against a tile whose
     right edge is x=112), so the dot's centre moves onto the border — half its
     11px on each side — and the edge it anchors now touches the step.
     Left/right only; the `ai_*` cluster ports (top/bottom) are not part of the
     prototype's model and keep React Flow's default placement. */
  const standoff =
    position === Position.Left
      ? { left: -5.5 }
      : position === Position.Right
        ? { right: -5.5 }
        : {};

  return (
    <>
      <Handle
        id={`${direction}-${port.name}`}
        type={direction === 'in' ? 'target' : 'source'}
        position={position}
        isConnectable={!decorative}
        title={decorative ? undefined : `${port.name} (${port.type})`}
        /* Invisible until wanted — see `tamtree-port` in `tokens.css`. The
           prototype has no ports on its canvas, but it is a drawing and this
           is a graph you build: something has to be draggable, so the dot
           resolves on hovering the step and while a connection is in flight,
           and is not there the rest of the time.

           `connecting` is the second half of that: React Flow's own
           `connectionindicator` marks *valid ends* mid-drag, but at rest it
           marks every startable handle too, so it cannot tell the two apart
           on its own. Pairing it with the store's `inProgress` is what lets
           the whole canvas show you where a dragged connection can land
           without lighting every port on the canvas the rest of the time. */
        className={cn(
          !decorative && 'tamtree-port',
          !decorative && connecting && 'tamtree-port-connecting',
          /* A picture of a finished run has no ports to offer, only anchors
             for its lines. Drawing the dot would put a control on a surface
             where nothing can be controlled. */
          decorative && '!opacity-0',
        )}
        style={{
          ...placement,
          ...standoff,
          width: 11,
          height: 11,
          background: 'var(--surface)',
          border: `2px solid ${borderColor}`,
        }}
      />
      {/* Multi-port labels sit *outside* the tile now — inside a 72px box they
          would collide with the icon. They keep their existing geometry
          (offset along the edge, centred on the handle), only the anchor
          changed. */}
      {labeled && (
        <span
          className="pointer-events-none absolute whitespace-nowrap text-xs font-semibold text-ink-3"
          style={
            position === Position.Right
              ? { left: TILE_SIZE + 8, top: offset, transform: 'translateY(-50%)' }
              : position === Position.Left
                ? { right: TILE_SIZE + 8, top: offset, transform: 'translateY(-50%)' }
                : position === Position.Bottom
                  ? { left: offset, top: TILE_SIZE + 8, transform: 'translateX(-50%)' }
                  : { left: offset, bottom: TILE_SIZE + 8, transform: 'translateX(-50%)' }
          }
        >
          {port.name}
        </span>
      )}
    </>
  );
}

/**
 * The data ports a step offers, split the way both surfaces split them.
 *
 * A step whose manifest has not loaded has no ports to draw and no way to
 * guess: it gets none, and the surface falls back to whatever it does for an
 * unknown step. Never invent a `main` — an edge anchored to a handle that the
 * manifest turns out not to have is an edge React Flow silently drops.
 */
export function dataPorts(manifest: NodeManifest | undefined): {
  in: PortSpec[];
  out: PortSpec[];
} {
  return {
    in: (manifest?.inputs ?? []).filter((port) => DATA_PORT_TYPES.has(port.type)),
    out: (manifest?.outputs ?? []).filter((port) => DATA_PORT_TYPES.has(port.type)),
  };
}
