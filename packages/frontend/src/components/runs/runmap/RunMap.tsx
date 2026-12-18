/**
 * **the run map**: the workflow, drawn as its author drew it, with what
 * the run did painted onto it.
 *
 * The design calls this "the single highest-value addition for a non-technical
 * reader", and the reason is in its own example: a failed run reads *green,
 * green, green, red `0 items`, two greyed cards* — the diagnosis is available
 * before a word has been read. The tree below answers *what happened in what
 * order*; this answers *where in the workflow*, which is the question somebody
 * who did not write the workflow actually arrives with.
 *
 * **Read-only React Flow, and no layout pass**. The gate on this phase
 * was that the prototype's flexbox strip cannot draw a branch, and the answer
 *  reached for was to reuse the editor's React Flow layout rather than
 * reimplement one. It turns out there is nothing to reuse and nothing to
 * compute: a published version's definition stores every node's `position`, so
 * the map draws the arrangement the author made. Branches, parallel ports and
 * a loop wired back on itself all come out right because they were right on the
 * canvas.
 *
 * **It does not take the wheel.** `zoomOnScroll` is off and `preventScrolling`
 * is off, so scrolling over the map scrolls the page — a panel that swallows
 * the wheel is the same broken promise `RunWorkspace` was built to keep, in a
 * different form. Dragging pans, and `fitView` means the common case needs
 * neither.
 *
 * Nothing here is editable: no dragging nodes, no connecting, no deleting. This
 * is a picture of something that already happened.
 */

import { Background, Controls, ReactFlow, type Edge } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { useEffect, useMemo, useState } from 'react';

import { EDGE_TYPES, type DataEdgeData } from '../../../editor/canvas/DataEdge';
import { RunMapNode, type RunMapFlowNode } from './RunMapNode';
import { mapContentHeight, runMapCards, runMapLinks, type RunMapInput } from './run-map';

const NODE_TYPES = { runMapCard: RunMapNode };

/**
 * Below this the map is a keyhole, and the timeline is the view that fits.
 *
 * A branching run needs two `NODE_SLOT_W` columns side by side with a
 * connector label between them — call it 700px of workspace, which after the
 * shell's 232px rail and the page's 64px frame is about 1000px of window. 900
 * is the same threshold read a little generously, because `fitView` will shrink
 * to fit and a slightly tight map still beats no map.
 *
 * A **viewport** query rather than a container query, unlike `workspace-layout`
 * — and the difference is real: that one chooses how to lay a component out,
 * which is CSS's job, and this one chooses which component to mount, which is
 * not. Rendering both and hiding one would mount React Flow on a phone to show
 * nobody anything.
 */
export const MAP_NEEDS_PX = 900;

export function useMapFits(): boolean {
  const [fits, setFits] = useState(
    () => typeof window === 'undefined' || (window.matchMedia?.(`(min-width: ${MAP_NEEDS_PX}px)`)?.matches ?? true),
  );
  useEffect(() => {
    const query = window.matchMedia?.(`(min-width: ${MAP_NEEDS_PX}px)`);
    if (!query) return;
    const onChange = () => setFits(query.matches);
    query.addEventListener('change', onChange);
    return () => query.removeEventListener('change', onChange);
  }, []);
  return fits;
}

export interface RunMapProps extends RunMapInput {
  /** Whether the run has ended — `cardStateWord` needs it to tell *Queued* from
   *  *Didn't run*, which is the same absence read at two different times. */
  runFinished: boolean;
  /** The step the workspace below is showing, so the two agree about what is
   *  being read. */
  selectedId?: string | null;
  onSelect: (nodeId: string) => void;
  className?: string;
  /** A lower ceiling than `MAP_MAX_H`, for a map docked over the step pane. */
  maxHeight?: number;
}

/** `fitViewOptions.padding`, as the fraction it is — shared with the height
 *  below so the box is sized to the picture *plus the air fitView will insist
 *  on*, rather than to the picture and then padded again inside it. */
const FIT_PADDING = 0.15;

/** The floor and the ceiling on the panel (`mapContentHeight` explains why the
 *  middle is content-derived). The floor is the design's own `.map-wrap` at a
 *  short run; the ceiling is where a picture stops being a panel on a page. */
/** How far `fitView` may shrink a crew. A crew is drawn as a column of
 *  members, so seven of them fit the panel only at half size, where the names
 *  and `not asked` are too small to read. Below this the map stops shrinking
 *  and the column runs past the frame, a drag away. A workflow is not floored:
 *  it is drawn left to right and fits at full size until it is long, and a long
 *  one is read for its shape first. */
const CREW_FIT_MIN_ZOOM = 0.8;

/** The same floor for a crew docked over the step pane, where the strip
 *  is short: a smaller crew that shows the lead and whom it asked beats a
 *  readable one with the lead cut off. Names still read at this size. */
const CREW_DOCKED_FIT_MIN_ZOOM = 0.65;

const MAP_MIN_H = 200;
const MAP_MAX_H = 460;

/** The run page's map, docked on top of the step pane. Short enough that
 *  the map and the pane it selects into fit one screen together: a branch's
 *  labels need 280px, and a crew fits it at `CREW_DOCKED_FIT_MIN_ZOOM`. */
export const MAP_DOCKED_MAX_H = 280;

export function RunMap({
  runFinished,
  selectedId,
  onSelect,
  className,
  maxHeight = MAP_MAX_H,
  ...input
}: RunMapProps) {
  const cards = useMemo(
    () => runMapCards(input),
    [input.definition, input.graph, input.passes, input.durations, input.manifestOf, input.nameOf, input.crew],
  );

  const height = Math.round(
    Math.min(
      maxHeight,
      Math.max(Math.min(MAP_MIN_H, maxHeight), mapContentHeight(cards) * (1 + 2 * FIT_PADDING)),
    ),
  );

  const nodes = useMemo<RunMapFlowNode[]>(
    () =>
      cards.map((card) => ({
        id: card.id,
        type: 'runMapCard' as const,
        position: card.position,
        data: { card, runFinished, selected: card.id === selectedId, onSelect },
        draggable: false,
        connectable: false,
        // React Flow's own selection is not this map's: the page has exactly
        // one selected step and the workspace owns it.
        selectable: false,
      })),
    /* `cards` is memoised on the fields it reads — not on `input`, which is a
       rest-spread of props and so a new object every render, which would make
       both memos do nothing at all. */
    [cards, runFinished, selectedId, onSelect],
  );

  /**
   * **The canvas's own connection** (`EDGE_TYPES.data`), not a styled default.
   *
   *  applied to the other half of the picture. `RunMapNode` was rebuilt to
   * draw the canvas's *tile*, and the lines between the tiles stayed what they
   * had always been: a bezier hairline with the port name and the count
   * concatenated into one flat SVG label. Put the two windows side by side and
   * the workflow was drawn twice — orthogonal with an arrowhead and two chips
   * in the editor, curved and captioned here.
   *
   * `DataEdge` needs nothing this map does not already have: `runState` is the
   * same `EdgeRunState` `run-graph` decides for both surfaces, `count` is the
   * same measured number, and `portLabel` is the same port name. The two
   * behaviours it adds on the canvas both stay off here by construction —
   * `insertable` is unset, so no "+"; and `useEdgeInsert` returns `null` with
   * no canvas listening, so it could not act on one anyway.
   */
  const edges = useMemo<Edge[]>(
    () =>
      runMapLinks(input).map((link) => ({
        id: link.id,
        type: 'data' as const,
        source: link.source,
        /* Named, exactly as `convert.ts` names them on the canvas. An edge
           anchored to the node rather than to a port leaves every branch from
           the same pixel, so a gate's `approved` and `rejected` share a trunk
           and read as one line that forks — which is not what the flow does. */
        sourceHandle: `out-${link.sourcePort}`,
        target: link.target,
        targetHandle: `in-${link.targetPort}`,
        data: {
          runState: link.state,
          count: link.count,
          portLabel: link.port,
        } satisfies DataEdgeData,
      })),
    // Likewise — and `runMapLinks` reads only these three.
    [input.definition, input.graph, input.crew],
  );

  /* At the floor a crew no longer fits, and centring on the whole column would
     put the lead in the middle and cut off whoever sits at the ends, asked or
     not. So the fit is aimed at the lead and the members it asked: the part
     of the picture this turn is about. A turn that asked nobody fits the
     whole crew as before. */
  const crew = input.crew;
  const fitNodes = useMemo(() => {
    const asked = crew?.members.filter((member) => member.asked > 0) ?? [];
    return crew && asked.length
      ? [{ id: crew.leadId }, ...asked.map((member) => ({ id: member.id }))]
      : undefined;
  }, [crew]);

  return (
    /* The height is the picture's, not the window's — see `mapContentHeight`.
       Inline rather than a class because it is a computed number, and the
       caller's `className` still owns the frame and may cap it. */
    <div className={className} style={{ height }}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        fitView
        fitViewOptions={{
          padding: FIT_PADDING,
          maxZoom: 1,
          minZoom: crew
            ? maxHeight < MAP_MAX_H
              ? CREW_DOCKED_FIT_MIN_ZOOM
              : CREW_FIT_MIN_ZOOM
            : undefined,
          nodes: fitNodes,
        }}
        proOptions={{ hideAttribution: true }}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        edgesFocusable={false}
        zoomOnScroll={false}
        zoomOnDoubleClick={false}
        preventScrolling={false}
        panOnScroll={false}
        minZoom={0.2}
        maxZoom={1.5}
        aria-label="The run, start to finish"
      >
        <Background gap={16} />
        <Controls showInteractive={false} position="bottom-right" />
      </ReactFlow>
    </div>
  );
}
