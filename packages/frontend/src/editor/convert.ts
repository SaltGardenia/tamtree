/**
 * Graph ↔ flow conversion (unit-test target). The canvas edits React
 * Flow nodes/edges; saving converts back to the canonical
 * FlowDefinition with `nodes_in_order` computed here at save time by
 * topological sort over data edges — never derived at run time.
 */

import type { Edge, Node } from '@xyflow/react';

import { isProjectedId } from './projection-ids';

import type { TriggerHealth } from '../lib/api/flows';
import { EMPTY_CREW_LAYOUT, memberPosition, type CrewLayout } from './canvas/crew-layout';
import { CREW_LEAD_TYPES, WEBHOOK_TRIGGER_TYPES } from './flow-lint';
import type { LastRunTelemetry } from './run/last-run';
import {
  DELEGATE_EDGE_LABEL,
  memberSlot,
  projectMembers,
  type SyntheticMemberNode,
} from './members/members-projection';
import type {
  Connection,
  FlowDefinition,
  NodeInstance,
  NodeManifest,
  PinnedData,
  RunStatus,
} from './types';
import { TILE_SIZE } from './canvas/tiles';
import { DEFAULT_NODE_SETTINGS } from './types';
import type { TileRunState } from './run/run-graph';
import type { RunWaiting } from './run/run';
import { displayTimeZone } from '../lib/ui/format';

export interface TamtreeNodeData {
  instance: NodeInstance;
  manifest: NodeManifest | undefined;
  /** What the *wire* said about this step — the live SSE stream's own word.
   *  Owns everything strictly about a step in flight: the elapsed ticker, the
   *  failure text, the link to the trace. */
  runStatus: RunStatus;
  /** What the *graph* concluded, which is a superset — it adds `queued`
   *  and `skipped`, neither of which any single step can report about itself
   *  (`run-graph.ts`). This is what the tile draws. Two fields rather than one
   *  because they answer different questions and only one of them survives a
   *  reload: `runStatus` needs a live stream, `runState` is derived from the
   *  run's own rows. Undefined on a synthetic node, where the tile falls back
   *  to `runStatus`. */
  runState?: TileRunState;
  /** This step's output is pinned: test runs reuse the pinned items. */
  pinned?: boolean;
  /** Edited since the run on screen (⟳). */
  changedSinceRun?: boolean;
  /** Tested / stale / untested / failed. */
  buildState?: 'tested' | 'stale' | 'untested' | 'failed';
  /** This trigger's registration health, once the flow is active.
   *  Undefined on every non-trigger node and on unregistered triggers. */
  health?: TriggerHealth;
  /** A crew lint problem anchored to this node (dead step, second
   *  lead, trigger-in-crew), shown as a warning chip. Undefined when clean. */
  lintMessage?: string;
  /** Why this step failed, as the worker reported it (`run_failed`'s `message`,
   *  matched on its `node_id`). Rendered on the canvas beside the failed tile
   *  rather than in a tooltip — a red tile that won't say what went wrong is
   *  the worst version of an error state. Undefined unless this node is the
   *  one the worker blamed. */
  runError?: string;
  /** The run the status came from, so the failure chip can link to its trace.
   *  Undefined outside a run. */
  runId?: string;
  /** When this session's own run started *this* step (`Date.now()` at
   *  `step_start`), so the tile can tick an elapsed pill while it runs.
   *  Undefined outside a run; null once the step is no longer running — see
   *  `NodeRunState.startedAt`. */
  startedAt?: number | null;
  /** The step is suspended, waiting for a callback or a poll, until a
   *  deadline (`NodeRunState.waiting`). Undefined outside a run. */
  runWaiting?: RunWaiting | null;
  /** The SSE stream carrying this run has been down long enough to say so
   *  (`RunProgress.connection`). The tile keeps its last known state — that is
   *  the honest thing to do with no news — but stops *animating* it: a pulsing
   *  border and a ticking elapsed pill are both claims about right now, and
   *  neither is true once the stream is gone. */
  runStale?: boolean;
  /** Step Workbench: in the run on screen this step ran as a dry run — it
   *  built its request and sent nothing (`NodeRunState.dryRun`). Undefined
   *  outside a run and on every step that ran for real. */
  runDryRun?: boolean;
  /** In the run on screen this side-effecting step sent for
   *  real — the other half of `runDryRun`, so the canvas states both. */
  runSent?: boolean;
  /** The inspector's "Run from here" is hovered and this step is **not** in
   *  the scope that run would touch. The dim is the count in the footer drawn
   *  on the graph — the count says how many, this says which. Undefined (not
   *  `false`) when nothing is hovered, so the common case adds no node data. */
  outOfScope?: boolean;
  /** The pointer is on this step's row in the run panel.
   *  Undefined otherwise, like `outOfScope`. */
  planHover?: boolean;
  /** What a *pending composer proposal* would do to this step — or, for
   *  `applied`, what the turn the user just approved did to it. Undefined (not
   *  a `'none'` member) when there is no proposal, so the common case adds no
   *  node data.
   *
   *  `added` is a **ghost**: that tile is drawn from the proposed definition
   *  and is not in the canvas's node state at all, so it cannot be dragged,
   *  selected, deleted or saved. The other three mark a tile that is really
   *  there. */
  proposed?: 'added' | 'edited' | 'removed' | 'applied';
  /** This step runs a child flow that can be expanded in place. The tile
   *  draws a visible Expand/Collapse pill from it — the canvas owns expansion
   *  state, so the tile is told rather than asked. Undefined on every step
   *  that is not a resolvable child-flow step. */
  /** This step runs a child flow that has been edited in this canvas and not
   *  yet saved. Matters most on a *collapsed* tile, where the edits are on
   *  screen nowhere and this is the only evidence they exist. */
  childDirty?: boolean;
  expansion?: {
    readonly expanded: boolean;
    readonly onToggle: () => void;
    /** Why this step will not expand, when it will not. Shown in place of the
     *  frame, because an affordance that does nothing reads as broken. */
    readonly refused?: string;
  };
  /** This step was just spliced into a connection — play the entrance once.
   *  Presentation only; never serialised (only `data.instance` is), so it does
   *  not survive an undo/redo round trip, which is the right answer: restoring
   *  a graph is not the same event as building one. */
  entering?: boolean;
  /** This step's last finished-run telemetry ("ran 2m ago · 180ms ·
   *  $0.002"), history only. Undefined while the flow's runs are still
   *  loading or it has none; the tile itself decides whether to *show* it
   *  (selected/hovered, not collapsed, no live run in this session — see
   *  `TamtreeNode`). */
  lastRun?: LastRunTelemetry | null;
  [key: string]: unknown;
}

export type CanvasNode = Node<TamtreeNodeData, 'tamtree'>;

const SCHEDULE_TRIGGER_TYPE = 'tamtree.schedule_trigger';

export function edgeId(connection: Connection): string {
  const { from_node, from_port, to_node, to_port } = connection;
  return `${from_node}.${from_port}->${to_node}.${to_port}`;
}

export function flowToGraph(
  definition: FlowDefinition,
  manifests: Map<string, NodeManifest>,
): { nodes: CanvasNode[]; edges: Edge[] } {
  const nodes: CanvasNode[] = definition.nodes.map((instance) => ({
    id: instance.id,
    type: 'tamtree',
    position: { x: instance.position[0], y: instance.position[1] },
    data: {
      instance,
      manifest: manifests.get(instance.type),
      runStatus: 'idle',
      pinned: Boolean(definition.pinned_data?.[instance.id]?.length),
    },
  }));
  const edges: Edge[] = definition.connections.map((connection) => ({
    id: edgeId(connection),
    // `data` is the registered `DataEdge` (see `EDGE_TYPES`). Tagged here and
    // in `onConnect` so every edge on the canvas has the same renderer —
    // an untagged edge silently falls back to React Flow's default bezier,
    // which is how you end up with two visual languages in one graph.
    type: 'data',
    source: connection.from_node,
    sourceHandle: `out-${connection.from_port}`,
    target: connection.to_node,
    targetHandle: `in-${connection.to_port}`,
  }));
  return { nodes, edges };
}

function handlePort(handle: string | null | undefined, prefix: string): string {
  if (!handle) return 'main';
  return handle.startsWith(prefix) ? handle.slice(prefix.length) : handle;
}

export function graphToConnections(edges: Edge[]): Connection[] {
  return edges.map((edge) => ({
    from_node: edge.source,
    from_port: handlePort(edge.sourceHandle, 'out-'),
    to_node: edge.target,
    to_port: handlePort(edge.targetHandle, 'in-'),
  }));
}

const DATA_PORT_PREFIX_TYPES = new Set(['main', 'error']);

function isDataEdge(
  connection: Connection,
  nodesById: Map<string, CanvasNode>,
): boolean {
  const source = nodesById.get(connection.from_node);
  const spec = source?.data.manifest?.outputs.find((port) => port.name === connection.from_port);
  return spec === undefined || DATA_PORT_PREFIX_TYPES.has(spec.type);
}

/**
 * Deterministic Kahn's over data edges, ties broken by the previous stored
 * order then node id — the same definition always serializes identically.
 * Throws on cycles (the canvas rejects them before save).
 */
export function computeNodesInOrder(
  nodes: CanvasNode[],
  edges: Edge[],
  previousOrder: string[] = [],
): string[] {
  const nodesById = new Map(nodes.map((node) => [node.id, node]));
  const rank = new Map(previousOrder.map((id, index) => [id, index]));
  const byStableOrder = (a: string, b: string) =>
    (rank.get(a) ?? Number.MAX_SAFE_INTEGER) - (rank.get(b) ?? Number.MAX_SAFE_INTEGER) ||
    a.localeCompare(b);

  const indegree = new Map<string, number>(nodes.map((node) => [node.id, 0]));
  const outgoing = new Map<string, string[]>(nodes.map((node) => [node.id, []]));
  for (const connection of graphToConnections(edges)) {
    if (!nodesById.has(connection.from_node) || !nodesById.has(connection.to_node)) continue;
    if (!isDataEdge(connection, nodesById)) continue;
    outgoing.get(connection.from_node)?.push(connection.to_node);
    indegree.set(connection.to_node, (indegree.get(connection.to_node) ?? 0) + 1);
  }

  const order: string[] = [];
  const remaining = nodes.map((node) => node.id).sort(byStableOrder);
  while (remaining.length > 0) {
    const readyIndex = remaining.findIndex((id) => (indegree.get(id) ?? 0) === 0);
    if (readyIndex === -1) {
      throw new Error(`cycle through main ports involving nodes ${remaining.sort().join(', ')}`);
    }
    const [ready] = remaining.splice(readyIndex, 1);
    order.push(ready);
    for (const successor of outgoing.get(ready) ?? []) {
      indegree.set(successor, (indegree.get(successor) ?? 0) - 1);
    }
  }
  return order;
}

export function graphToFlow(
  nodes: CanvasNode[],
  edges: Edge[],
  previous: FlowDefinition,
  pinnedData?: PinnedData,
  // Belt-and-braces: a graph edit bug (or any future one shaped like
  // it) can leave an edge pointing at a node that isn't on the canvas. That
  // used to reach the server as a connection to an unknown node, failing Save
  // outright. Dropping it here instead turns a hard failure into a recoverable
  // one; `onDroppedConnections` lets the caller surface what was dropped
  // rather than losing it silently.
  onDroppedConnections?: (dropped: Connection[]) => void,
): FlowDefinition {
  // Guard: synthetic crew-member and sub-workflow nodes/edges are an
  // editor-side projection
  // and must never reach `definition.nodes`. The canvas merges them only into
  // the React Flow display graph, so in practice they don't arrive here — but
  // stripping them unconditionally makes the invariant hold no matter how a
  // caller wires the merge, and pins it with a test.
  nodes = nodes.filter((node) => !isProjectedId(node.id));
  edges = edges.filter((edge) => !isProjectedId(edge.id) && !isProjectedId(edge.target));
  const nodeIds = new Set(nodes.map((node) => node.id));
  const dangling = edges.filter((edge) => !nodeIds.has(edge.source) || !nodeIds.has(edge.target));
  if (dangling.length > 0) {
    edges = edges.filter((edge) => nodeIds.has(edge.source) && nodeIds.has(edge.target));
    onDroppedConnections?.(graphToConnections(dangling));
  }
  // Pins survive graph edits but never outlive their node.
  const pins = Object.entries(pinnedData ?? previous.pinned_data ?? {}).filter(
    ([nodeId, items]) => nodeIds.has(nodeId) && items.length > 0,
  );
  return {
    api_version: 'tamtree.dev/v1',
    flow_type: previous.flow_type,
    nodes: nodes.map((node) => ({
      ...node.data.instance,
      position: [node.position.x, node.position.y],
    })),
    connections: graphToConnections(edges),
    nodes_in_order: computeNodesInOrder(nodes, edges, previous.nodes_in_order),
    ...(pins.length > 0 ? { pinned_data: Object.fromEntries(pins) } : {}),
    ...(previous.settings ? { settings: previous.settings } : {}),
    // Flow-level state the canvas does not own, carried forward explicitly:
    // this function rebuilds the definition from the graph, so anything not
    // named here is deleted by the next node drag.
    ...(previous.variables ? { variables: previous.variables } : {}),
  };
}

export const MEMBER_NODE_TYPE = 'member';

/** The MemberNode's target handle id — where the lead's "delegates to" edge
 *  lands (shared between the node component and the edge builder). */
export const MEMBER_TARGET_HANDLE = 'member-in';

/** First-paint dimensions for a synthetic member node. React Flow v12 hides a
 *  node until it has dimensions, and it can't retain the *measured* size of our
 *  re-projected (fresh-reference, unmeasured) nodes across renders — so without
 *  these they'd stay `visibility:hidden` forever (the defect). The
 *  ResizeObserver still feeds a real size back as `measured` (`member-dims.ts`).
 *
 *  `TILE_SIZE` square, because a member *is* a tile now. They were 180×48
 *  — the old card's fixed width and a header-only height estimate — and the pair
 *  mattered more than a seed usually does: the member's box is what the auto
 *  layout is pitched against, and a first frame laid out for a 180px card then
 *  re-measured to 60px is a canvas that visibly jumps. */
export const MEMBER_NODE_INITIAL_WIDTH = TILE_SIZE;
export const MEMBER_NODE_INITIAL_HEIGHT = TILE_SIZE;

/** The dashed slot where a crew's first member will stand. A node type
 *  of its own rather than a flag on `MemberNode`: it has no member behind it,
 *  nothing to select and nothing to inspect, and every one of those would have
 *  been an `if` inside a component whose whole job is drawing one member. */
export const MEMBER_GHOST_NODE_TYPE = 'memberGhost';

/** Delegate edges are drawn by `DataEdge`, like every other edge on the canvas
 *  — see the note where they are built. */
const DELEGATE_EDGE_TYPE = 'data';

/** The ghost's id. Deterministic like every other projected id, and prefixed
 *  `member:` so `isSyntheticMemberId` already refuses to serialize it. */
export function memberGhostId(agentNodeId: string): string {
  return `member:${agentNodeId}:ghost`;
}

export type MemberGhostCanvasNode = Node<Record<string, unknown>, typeof MEMBER_GHOST_NODE_TYPE>;

/** Data on a synthetic crew-member node. Carries the whole `SyntheticMemberNode`
 *  (name/description/counts + the opaque source-of-truth `member` object and its
 *  `agentNodeId`), so the member inspector can commit an edit back to the right
 *  Agent node. */
export interface MemberNodeData {
  member: SyntheticMemberNode;
  /** This member's lint issue, set by the canvas (`crewAgentLint`). */
  lintMessage?: string;
  /** What the pinned run did with this member, from the run graph (a
   *  member's state comes from its delegations: it has no step row). */
  runState?: TileRunState;
  [key: string]: unknown;
}

export type MemberCanvasNode = Node<MemberNodeData, typeof MEMBER_NODE_TYPE>;

/** The lead Agent node of a crew graph (the first real node whose type is a
 *  crew lead), or null when the crew has none yet. */
export function crewLeadCanvasNode(
  nodes: CanvasNode[],
  leadTypes: ReadonlySet<string> = CREW_LEAD_TYPES,
): CanvasNode | null {
  return nodes.find((node) => leadTypes.has(node.data.instance.type)) ?? null;
}

/**
 * The crew-member projection as React Flow nodes + "delegates to" edges, ready
 * to merge into the display graph. Empty for pipelines and for a crew with no
 * lead — so pipeline canvases get **zero** synthetic nodes. Derived from
 * the live canvas nodes (not the mount definition) so member edits reflect
 * immediately. These are display-only: they never enter the persisted `nodes`
 * state, and `graphToFlow` strips them anyway.
 */
export function crewMemberGraph(
  flowType: FlowDefinition['flow_type'],
  nodes: CanvasNode[],
  /** Where members have been dragged to, as offsets from the lead. Empty
   *  for every crew nobody has rearranged, which is the common case — a member
   *  without an entry sits at the slot `memberSlot` gives it. */
  layout: CrewLayout = EMPTY_CREW_LAYOUT,
  leadTypes: ReadonlySet<string> = CREW_LEAD_TYPES,
): { nodes: (MemberCanvasNode | MemberGhostCanvasNode)[]; edges: Edge[] } {
  if (flowType !== 'crew') return { nodes: [], edges: [] };
  const lead = crewLeadCanvasNode(nodes, leadTypes);
  if (!lead) return { nodes: [], edges: [] };

  const { memberNodes, delegateEdges } = projectMembers(lead.data.instance);

  /* A lead with nobody beside it is a canvas with one tile on it and no
     sign it is supposed to have people. The ghost stands at the slot the first
     member will occupy — `projectMembers` of a one-member crew — so the member
     appears exactly where it was, and it goes the moment there is one. */
  if (memberNodes.length === 0) {
    const ghostId = memberGhostId(lead.id);
    return {
      nodes: [
        {
          id: ghostId,
          type: MEMBER_GHOST_NODE_TYPE,
          // The slot the first member will take — `memberSlot(pos, 0, 1)` is
          // exactly what `projectMembers` gives a one-member crew.
          position: memberSlot(lead.data.instance.position, 0, 1),
          data: {},
          deletable: false,
          draggable: false,
          selectable: false,
          initialWidth: MEMBER_NODE_INITIAL_WIDTH,
          initialHeight: MEMBER_NODE_INITIAL_HEIGHT,
        },
      ],
      edges: [
        {
          id: `delegate:${lead.id}:ghost`,
          type: DELEGATE_EDGE_TYPE,
          source: lead.id,
          target: ghostId,
          sourceHandle: 'out-main',
          targetHandle: MEMBER_TARGET_HANDLE,
          selectable: false,
          deletable: false,
          reconnectable: false,
          /* Dashed and unlabelled: there is no delegation here yet, and
             "delegates to" over an empty slot would be a claim. `DataEdge`
             spreads `style` before its own stroke and only overrides the dash
             for a proposal or a skipped run, neither of which this is. */
          style: { strokeDasharray: '4 4' },
        },
      ],
    };
  }

  return {
    nodes: memberNodes.map((member) => ({
      id: member.id,
      type: MEMBER_NODE_TYPE,
      /* The auto-layout slot, unless this member has been dragged off it.
         The offset is measured from the lead, so the crew still travels as one
         when the lead moves — see `crew-layout.ts`. */
      position: memberPosition(member.position, lead.data.instance.position, layout[member.id]),
      data: { member },
      // Removed only through the inspector's confirm flow, never the Delete key
      // (its confirm is destructive).
      deletable: false,
      /* A member moves like anything else on the canvas. Its position is
         *not* in the document — `crew-layout.ts` says why it cannot be — so the
         drag is routed to the editor's own layout store by
         `partitionCanvasChanges` rather than to `useNodesState`. */
      draggable: true,
      // Seed dimensions so the node paints on the first frame; the measured size
      // (fed back via member-dims) takes over once the ResizeObserver reports it.
      initialWidth: MEMBER_NODE_INITIAL_WIDTH,
      initialHeight: MEMBER_NODE_INITIAL_HEIGHT,
    })),
    edges: delegateEdges.map((edge) => ({
      id: edge.id,
      /* The same renderer every other edge on this canvas uses. It was
         React Flow's default edge with a hand-rolled `label`/`labelStyle`/
         `labelBgStyle` — a bezier hairline with 10px text on a white box, beside
         pipeline edges that are orthogonal, arrowheaded and label their ports
         with the mock's chip. Two drawings for one idea, and the crew's was the
         one nobody would recognise. `portLabel` puts "delegates to" in that
         chip; `insertable` is absent, so no `+` appears — there is nothing to
         splice into a projection. */
      type: DELEGATE_EDGE_TYPE,
      data: { portLabel: DELEGATE_EDGE_LABEL },
      source: edge.source,
      target: edge.target,
      // Anchor from the lead's right-side data output to the member's own
      // handle — members fan out to the right, so the edge reads left-to-right.
      sourceHandle: 'out-main',
      targetHandle: MEMBER_TARGET_HANDLE,
      selectable: false,
      deletable: false,
      // Projected from the lead's member list, not from the connection graph:
      // there is no connection here to re-aim.
      reconnectable: false,
    })),
  };
}

const PATH_ALPHABET = 'abcdefghijklmnopqrstuvwxyz0123456789';

/** 16 characters from a 36-letter alphabet: ~82 bits, from the CSPRNG. */
export function randomPathSuffix(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (byte) => PATH_ALPHABET[byte % PATH_ALPHABET.length]).join('');
}

/** A fresh NodeInstance for a palette drop; ids are stable across edits.
 *
 *  Pure in its arguments — the id is derived from `existingIds`, not from any
 *  module-level counter. React 18 StrictMode (and any other caller that can
 *  run the same inputs twice, e.g. a double-invoked updater) must get back
 *  the *same* id both times, or an edge minted against the first call's id
 *  can end up referencing a node that a second call silently replaced. */
export function newNodeInstance(
  manifest: NodeManifest,
  position: { x: number; y: number },
  existingIds: ReadonlySet<string>,
): NodeInstance {
  const base = manifest.name.split('.').pop() ?? 'node';
  const suffixPattern = new RegExp(`^${base.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}_(\\d+)$`);
  let next = 1;
  for (const existingId of existingIds) {
    const match = suffixPattern.exec(existingId);
    if (match) next = Math.max(next, Number(match[1]) + 1);
  }
  const id = `${base}_${next}`;
  const params: Record<string, unknown> = {};
  for (const param of manifest.params) {
    if (param.default !== undefined && param.default !== null) params[param.name] = param.default;
  }
  // user-profile: a new schedule starts in the author's own timezone (the one
  // on their account, else the device's) rather than the manifest's UTC,
  // because "every day at 9" almost always means 9 where the author is.
  // Only at creation: an existing trigger's zone is never touched.
  if (manifest.name === SCHEDULE_TRIGGER_TYPE && 'timezone' in params) {
    params.timezone = displayTimeZone();
  }
  // A new webhook's URL is its authorisation until a signature is set, so
  // it starts unguessable (`hook-<16 random chars>`); the author can still
  // rename it. Random, so the one input that is not pure here — harmless, as
  // nothing is keyed on a path, and a double-invoked updater keeps one of two
  // equally good values.
  if (WEBHOOK_TRIGGER_TYPES.has(manifest.name) && params.path === undefined) {
    params.path = `hook-${randomPathSuffix()}`;
  }
  return {
    id,
    type: manifest.name,
    // Pin what the node was authored against: a declarative node
    // is edited as data, so a flow that does not record which version it drew
    // its params from cannot say what changed when the spec is bumped.
    type_version: manifest.version ?? 1,
    params,
    position: [position.x, position.y],
    settings: { ...DEFAULT_NODE_SETTINGS },
    credentials: {},
  };
}
