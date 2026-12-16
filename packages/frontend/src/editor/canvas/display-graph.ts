import type { Edge } from '@xyflow/react';

import type { ProposalOverlay } from '../composer/proposal';
import {
  MEMBER_NODE_TYPE,
  type CanvasNode,
  type MemberCanvasNode,
  type MemberGhostCanvasNode,
  type crewMemberGraph,
} from '../convert';
import type { MemberDims } from '../members/member-dims';
import type { RunGraph } from '../run/run-graph';
import { childFlowId, isChildFlowStep } from '../subflow/subflow-nodes';
import { parseSubflowNodeId, type SubflowRefusal } from '../subflow/subflow-projection';
import { offsetOf, toDisplay, type Point } from '../subflow/subflow-reflow';
import type { SubflowGroupNodeType } from '../subflow/subflow-types';
import type { DocRegistry } from './canvas-docs';
import { convergeLanes } from './edge-lanes';
import { isInsertableEdge } from './edge-insert';
import { edgePortLabel } from './edge-run-state';
import { SUBFLOW_HEADER_CLASS } from './SubflowGroupNode';
import { TILE_SIZE } from './tiles';

/* The canvas's display graph: what React Flow is handed, derived from `nodes`
   and `edges` state plus everything projected beside them (crew members, a
   proposal's ghosts, expanded sub-workflow frames and their children). Pure —
   FlowCanvas memoizes each call on exactly the inputs listed here. */

export type DisplayNode = CanvasNode | MemberCanvasNode | MemberGhostCanvasNode | SubflowGroupNodeType;

/** One frame's state in the sub-workflow projection. */
export type SubflowFrame =
  | {
      kind: 'expanded';
      width: number;
      height: number;
      childFlowId: string;
      childName: string;
      steps: number;
      unpublishedChanges: boolean;
      dirty: boolean;
      lockedBy: string | null;
    }
  | { kind: 'refused'; reason: SubflowRefusal };

/** The sub-workflow projection: each step's frame, and the child nodes and
 *  edges hung off the expanded ones. */
export interface SubflowGraph {
  frames: ReadonlyMap<string, SubflowFrame>;
  nodes: DisplayNode[];
  edges: Edge[];
}

/** A pending proposal's ghost steps and the connections that reach them. */
export interface GhostGraph {
  nodes: CanvasNode[];
  edges: Edge[];
}

type MemberGraph = ReturnType<typeof crewMemberGraph>;

/** Why a frame refused to open, in the words the canvas uses. Short, because
 *  it sits on a 72px tile; the reason is the useful half, not the apology. */
const REFUSAL_TEXT: Record<SubflowRefusal, string> = {
  cycle: 'runs this flow',
  'too-large': 'too big to open here',
  empty: 'no steps yet',
};

/** A React Flow handle id (`in-x` / `out-x`) as the port name it stands for. */
export function handleName(handle: string | null | undefined, prefix: 'in-' | 'out-'): string {
  if (!handle) return 'main';
  return handle.startsWith(prefix) ? handle.slice(prefix.length) : handle;
}

export interface DisplayNodesInput {
  nodes: CanvasNode[];
  nodeOffsets: ReadonlyMap<string, Point>;
  memberGraph: MemberGraph;
  selectedId: string | null;
  selectedIds: string[];
  memberDims: MemberDims;
  lintByNode: ReadonlyMap<string, string>;
  runGraphState: RunGraph;
  liveChildPositions: Record<string, { x: number; y: number }>;
  subflowGraph: SubflowGraph;
  docRegistry: DocRegistry;
  expandedSteps: ReadonlySet<string>;
  toggleExpanded: (stepId: string) => void;
  proposalView: ProposalOverlay | null;
  appliedNodes: ReadonlySet<string>;
  ghostGraph: GhostGraph;
  changeScope: ReadonlySet<string> | null;
  collapsing: ReadonlySet<string>;
}

/** The node list React Flow renders: real nodes (shifted, framed, marked),
 *  then the projected ghosts, sub-workflow children and crew members. */
export function displayNodesOf({
  nodes,
  nodeOffsets,
  memberGraph,
  selectedId,
  selectedIds,
  memberDims,
  lintByNode,
  runGraphState,
  liveChildPositions,
  subflowGraph,
  docRegistry,
  expandedSteps,
  toggleExpanded,
  proposalView,
  appliedNodes,
  ghostGraph,
  changeScope,
  collapsing,
}: DisplayNodesInput): DisplayNode[] {
  /* An expanded step becomes the frame: same node, same id, same handles,
     re-typed and sized. Nothing about its edges changes, because they were
     attached to the node and not to the tile. Real nodes stay first in the
     array, which is also React Flow's parent-before-child requirement for
     the projected children appended after them. */
  const withFrames = nodes.map((rawNode): DisplayNode => {
          /* The reflow, and the only place it is applied to a parent's node:
             everything downstream — the frame swap, the proposal marks, the
             projected children that hang off `parentId` — reads the shifted
             position from here. Children need no shift of their own; their
             positions are relative to the frame they sit in, so they travel
             with it (`projectSubflow`). */
          const offset = offsetOf(nodeOffsets, rawNode.id);
          const node: CanvasNode =
            offset.x === 0 && offset.y === 0
              ? rawNode
              : { ...rawNode, position: toDisplay(rawNode.position, offset) };
          const expandable =
            isChildFlowStep(node.data.instance.type) &&
            Boolean(childFlowId(node.data.instance.type, node.data.instance.params));
          const frame = subflowGraph.frames.get(node.id);
          if (!frame || frame.kind !== 'expanded') {
            /* Collapsed, or expanded-but-refused: still a tile, and it still
               needs the pill that opens it. */
            /* A dirty child that has been *collapsed* is the case this
               exists for. Its edits are real and on screen nowhere — without
               a mark on the tile there is no evidence unsaved work exists at
               all, and the author would reload and lose it. */
            const childId = childFlowId(node.data.instance.type, node.data.instance.params);
            const childDirty = Boolean(childId && docRegistry.get(childId)?.dirty);
            return expandable
              ? {
                  ...node,
                  data: {
                    ...node.data,
                    childDirty,
                    expansion: {
                      expanded: expandedSteps.has(node.id),
                      onToggle: () => toggleExpanded(node.id),
                      refused: frame?.kind === 'refused' ? REFUSAL_TEXT[frame.reason] : undefined,
                    },
                  },
                }
              : node;
          }
          const closing = collapsing.has(node.id);
          return {
            ...node,
            type: 'subflowGroup',
            /* Down to a tile while it is shutting, so the box travels instead
               of vanishing. The swap to a real tile happens at the end of
               that, between two boxes of the same size. */
            width: closing ? TILE_SIZE : frame.width,
            height: closing ? TILE_SIZE : frame.height,
            /* A frame is far bigger than the tile it replaces, so it will
               overlap whatever sat beside the step. Neighbours are not moved
               (v1 does no auto-relayout), which means one of the two has to
               win the overlap — and it has to be the frame, or a neighbour
               paints over the frame's own header and the collapse button
               becomes unclickable. */
            zIndex: 1,
            /* The header is the only drag handle, so a finger anywhere else
               inside the frame pans the canvas instead of moving the step. */
            dragHandle: `.${SUBFLOW_HEADER_CLASS}`,
            data: {
              ...node.data,
              subflow: {
                childFlowId: frame.childFlowId,
                childName: frame.childName,
                steps: frame.steps,
                unpublishedChanges: frame.unpublishedChanges,
                dirty: frame.dirty,
                lockedBy: frame.lockedBy,
                closing,
                onCollapse: () => toggleExpanded(node.id),
              },
            },
          } as SubflowGroupNodeType;
        });

  /* What a pending proposal — or the one just applied — says about each
     real tile. Display-only, like the ghosts below: writing a mark that lives
     for one decision into `nodes` state would put it on the path every save
     runs through. */
  const marked =
    proposalView || appliedNodes.size > 0
      ? withFrames.map((node): DisplayNode => {
          const mark =
            proposalView?.nodes.get(node.id) ??
            (appliedNodes.has(node.id) ? ('applied' as const) : undefined);
          /* The cast is the same one the frame swap above needs: TypeScript
             will not distribute a spread across a union of node types, and
             every member of that union carries `data`. */
          return mark ? ({ ...node, data: { ...node.data, proposed: mark } } as DisplayNode) : node;
        })
      : withFrames;

  if (
    memberGraph.nodes.length === 0 &&
    subflowGraph.nodes.length === 0 &&
    ghostGraph.nodes.length === 0
  ) {
    return marked;
  }
  return [
    ...marked,
    /* A ghost is out of `nodes` state, so the effect that dims everything
       a hovered change row does *not* name never reaches it. Same set, applied
       here. */
    ...ghostGraph.nodes.map((node) =>
      changeScope && !changeScope.has(node.id)
        ? { ...node, data: { ...node.data, outOfScope: true } }
        : node,
    ),
    /* Same two flags the member projection needs below, and for the same
       reason: React Flow cannot reconcile state for nodes that are not in
       `useNodesState`. `selected` is the one added for editable frames — a projected node is
       re-made every render with no flag, so without stamping it the tile
       never lights up, `onSelectionChange` never reports it, and anything
       reading `selectedIds` (⌘-click, the marquee, "Move into a loop")
       behaves as though the child's steps were not selected at all. */
    ...subflowGraph.nodes.map((node) => {
      const dims = memberDims[node.id];
      const live = liveChildPositions[node.id];
      /* Faded out while their frame shuts. They cannot be *unmounted*
         gracefully — no transition survives that — so they are taken to zero
         first and removed once they are already invisible. */
      const parent = parseSubflowNodeId(node.id)?.stepId;
      const closing = parent !== undefined && collapsing.has(parent);
      return {
        ...node,
        selected: selectedIds.includes(node.id) || node.id === selectedId,
        ...(live ? { position: live } : {}),
        ...(dims ? { measured: dims } : {}),
        ...(closing ? { style: { ...node.style, opacity: 0 } } : {}),
      };
    }),
    // Own the flags React Flow can't reconcile for out-of-state synthetic
    // nodes: `selected` from `selectedId`, and `measured` fed back from the
    // ResizeObserver (member-dims) so the node has dimensions and paints.
    ...memberGraph.nodes.map((node) => {
      const dims = memberDims[node.id];
      /* A member's own issue (`crewAgentLint`). The stamping effect
         only reaches `nodes` state, which a member is never in. */
      const lintMessage = lintByNode.get(node.id);
      /* And the run's verdict on it, which the stamping effect cannot
         reach for the same reason. Absent, it reads idle, as before. */
      const runState = runGraphState.nodes[node.id];
      const shown = {
        ...node,
        selected: node.id === selectedId,
        ...(dims ? { measured: dims } : {}),
      };
      return (lintMessage || runState) && node.type === MEMBER_NODE_TYPE
        ? { ...shown, data: { ...node.data, lintMessage, runState } }
        : shown;
    }),
  ];
}

export interface DisplayEdgesInput {
  edges: Edge[];
  nodes: CanvasNode[];
  memberGraph: MemberGraph;
  subflowGraph: SubflowGraph;
  runGraphState: RunGraph;
  frozen: boolean;
  proposalView: ProposalOverlay | null;
  ghostGraph: GhostGraph;
  selectedId: string | null;
}

/** The edge list React Flow renders: real edges decorated with run state, port
 *  label, lane and insertability, then the projected edges. */
export function displayEdgesOf({
  edges,
  nodes,
  memberGraph,
  subflowGraph,
  runGraphState,
  frozen,
  proposalView,
  ghostGraph,
  selectedId,
}: DisplayEdgesInput): Edge[] {
  /* One pass over the nodes rather than a `find` per edge end: this memo
     re-runs on every frame of a node drag (it depends on `nodes` for the
     port types), and O(edges × nodes) there is a real cost on a big flow. */
  const manifestById = new Map(nodes.map((node) => [node.id, node.data.manifest]));
  const typeOf = (id: string, handle: string | null | undefined, side: 'inputs' | 'outputs') =>
    manifestById
      .get(id)
      ?.[side].find((port) => port.name === handleName(handle, side === 'inputs' ? 'in-' : 'out-'))
      ?.type;
  /* Which connections land on the same input as another. An edge cannot see
     its siblings, and where it bends and where its chip sits both depend on
     them — see `edge-lanes.ts`. */
  const lanes = convergeLanes(edges);
  const decorated = edges.map((edge) => {
    const { state: runState, count } = runGraphState.edges[edge.id] ?? { state: 'idle' as const };
    const portLabel = edgePortLabel(edge.sourceHandle);
    const lane = lanes.get(edge.id);
    /* Whether a step can be spliced in here. Decided from the *port types*
       at both ends, so an Agent's `ai_model` attachment never offers one —
       there is no "between" in a 1:1 reference. Frozen with the rest of the
       canvas while the composer is mid-turn: the graph is about to
       be replaced wholesale. */
    const insertable =
      !frozen &&
      isInsertableEdge(
        typeOf(edge.source, edge.sourceHandle, 'outputs'),
        typeOf(edge.target, edge.targetHandle, 'inputs'),
      );
    const data = edge.data as
      | {
          runState?: string;
          portLabel?: string;
          insertable?: boolean;
          count?: number;
          proposed?: string;
          lane?: { index: number; count: number };
        }
      | undefined;
    /* What a pending proposal would do to this connection, marked on the
       real edge — an edge the proposal removes is still on the canvas until
       Apply, and dashing it red is the only way to say so. */
    const proposed = proposalView?.edges.get(edge.id);
    if (
      data?.runState === runState &&
      data?.portLabel === portLabel &&
      data?.insertable === insertable &&
      data?.count === count &&
      data?.proposed === proposed &&
      data?.lane?.index === lane?.index &&
      data?.lane?.count === lane?.count
    ) {
      return edge;
    }
    return {
      ...edge,
      data: { ...edge.data, runState, portLabel, insertable, count, proposed, lane },
    };
  });
  /* Projected edges (`member:…`, ghost delegate, sub-flow preview) are not in
     `useEdgesState` and ship `selectable: false`, so React Flow never marks
     them selected when their endpoint tile is — which is exactly when the
     lead's delegate lines should go brand, same as a pipeline edge beside a
     chosen step. Stamp it here from `selectedId`, the same flag the member
     tile reads. */
  const highlightIfConnected = (edge: Edge): Edge => {
    if (!selectedId || (edge.source !== selectedId && edge.target !== selectedId)) return edge;
    return edge.selected ? edge : { ...edge, selected: true };
  };
  return [
    ...decorated,
    ...ghostGraph.edges.map(highlightIfConnected),
    ...memberGraph.edges.map(highlightIfConnected),
    ...subflowGraph.edges.map(highlightIfConnected),
  ];
}
