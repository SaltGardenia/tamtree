/**
 * What a composer turn *proposes*, before anything touches the document.
 *
 * Until now a turn's product was applied the moment it arrived and Undo was the
 * only way back. The turn still produces a whole `FlowDefinition` (the wire
 * carries no patch — see `run.ts`'s `composer_done`), so the change list is
 * derived here rather than negotiated over the wire: **`diffDefinitions` is the
 * patch**. If the backend later emits a real patch with authored reasoning, the
 * renderer above this is already in place and only this module changes.
 *
 * Two consumers, deliberately fed by one comparison:
 *
 * - **The change list** (`changesBetween`) — rows in the Composer's build card.
 *   Frozen at the moment the turn lands: it is a statement about what *this
 *   turn* proposed, and a list that quietly rewrote itself as the canvas moved
 *   underneath would no longer be that.
 * - **The canvas overlay** (`proposalOverlay`) — which tiles are ghosts, which
 *   are marked, which edges are dashed. Recomputed against the *live* graph on
 *   every render, for the mirror-image reason: a ghost is a claim about what is
 *   on screen right now, and one left standing over a node the user has since
 *   deleted is a lie the canvas is telling.
 *
 * Both go through `compareGraphs`, so the count in the bar and the marks on the
 * canvas cannot disagree about how many changes there are.
 *
 * ## What is deliberately not a change
 *
 * **Position.** Every turn re-runs the worker's auto-layout, so almost every
 * proposal moves almost every node. Listing that would bury the one real edit
 * under fifteen "moved" rows, and a ghost tile drawn at a node's *new* position
 * beside the same node at its old one would read as a duplicate step. Positions
 * still apply on Apply — they are part of the definition — they just are not
 * something the user is asked to decide about.
 */

import { edgeId } from '../convert';
import { diffDefinitions, equalValue, type FlowGraph } from '../history/diff';
import type { Connection, FlowDefinition, NodeInstance } from '../types';

export type ChangeKind =
  | 'add_node'
  | 'update_node'
  | 'remove_node'
  | 'add_connection'
  | 'remove_connection'
  | 'settings';

export interface ProposedChange {
  /** Stable within one proposal — the React key, and the row's test handle. */
  id: string;
  kind: ChangeKind;
  /** The change as one line: "Add Fetch feed", "Rewire parity → combine". */
  title: string;
  /** What backs it up — the step's type, the params that moved — or null when
   *  the title already says everything. */
  detail: string | null;
  /** The nodes this row is about (hover highlights them, click goes to
   *  them). Empty only for a flow-settings row, which is about no step. */
  nodeIds: string[];
  /** The row points at a node that does not exist on the canvas yet, so a
   *  click frames the ghost rather than opening an inspector on a step the
   *  document has never heard of. */
  ghost: boolean;
}

/** What a proposal does to one tile that is already on the canvas, or to one it
 *  would add. `added` tiles are drawn as ghosts; the other two mark a real
 *  tile. */
export type NodeMark = 'added' | 'edited' | 'removed';
/** Edges have no "edited" — a connection either exists or it does not. */
export type EdgeMark = 'added' | 'removed';

/** The flow-level parts of a definition this module compares — everything that
 *  is not a node or a connection. */
export type FlowExtras = Partial<Pick<FlowDefinition, 'settings' | 'variables'>>;

/** A proposal, as much of it as a given consumer holds. */
export type ProposedGraph = FlowGraph & FlowExtras;

/**
 * Flow settings and variables, compared the one way both consumers must agree
 * on. `diff.ts` has never walked either — the version-history dialog it exists
 * for does not describe them — and a change list that silently dropped a
 * settings edit would say "2 changes" while applying three.
 *
 * **An absent key is not a change.** A proposal that carries no `settings` is
 * not proposing to delete the flow's settings; it simply did not touch them,
 * and the worker's definition routinely omits both. Reading `undefined` as
 * "cleared" put two phantom rows on every single proposal.
 */
export function extraChanges(base: FlowExtras, proposed: FlowExtras): ('settings' | 'variables')[] {
  const out: ('settings' | 'variables')[] = [];
  if (proposed.settings !== undefined && !equalValue(base.settings ?? null, proposed.settings)) {
    out.push('settings');
  }
  if (proposed.variables !== undefined && !equalValue(base.variables ?? null, proposed.variables)) {
    out.push('variables');
  }
  return out;
}

/** One step the proposal would change, both sides of it. */
export type NodeEdit = GraphComparison['edited'][number];

export interface ProposalOverlay {
  /** Canvas node id → mark. Includes the ghosts' own ids. */
  nodes: Map<string, NodeMark>;
  /** The before/after behind every `edited` mark, keyed by node id — what
   *  the inspector prints when that step is selected. Carried on the overlay
   *  rather than re-derived there, so the card and the tile's mark can never
   *  disagree about whether a step changed. */
  edits: Map<string, NodeEdit>;
  /** Canvas edge id (`edgeId`) → mark. Includes the ghost edges' ids. */
  edges: Map<string, EdgeMark>;
  /** The instances to draw as ghost tiles, straight from the proposal (so they
   *  land at the position the turn's layout chose for them). */
  ghostNodes: NodeInstance[];
  /** The connections to draw dashed, in the proposal's own terms. */
  ghostEdges: Connection[];
  /** The flow-level changes, which the canvas cannot draw but must still
   *  count — the bar saying "3 changes" beside a card listing four is the
   *  disagreement this whole module is arranged to prevent. */
  extras: ('settings' | 'variables')[];
}

export interface GraphComparison {
  added: NodeInstance[];
  removed: NodeInstance[];
  /** Nodes present on both sides whose configuration moved. */
  edited: { before: NodeInstance; after: NodeInstance; changedParams: string[]; renamed: boolean; retyped: boolean; noteChanged: boolean }[];
  connectionsAdded: Connection[];
  connectionsRemoved: Connection[];
}

/** The one comparison both consumers are built from. Node identity is `id`;
 *  connection identity is the full endpoint tuple, exactly as
 *  `diffDefinitions` decides it. */
export function compareGraphs(base: FlowGraph, proposed: FlowGraph): GraphComparison {
  const diff = diffDefinitions(base, proposed);
  const baseById = new Map(base.nodes.map((node) => [node.id, node]));
  const proposedById = new Map(proposed.nodes.map((node) => [node.id, node]));
  const connOf = (
    summary: { fromNode: string; fromPort: string; toNode: string; toPort: string },
  ): Connection => ({
    from_node: summary.fromNode,
    from_port: summary.fromPort,
    to_node: summary.toNode,
    to_port: summary.toPort,
  });

  return {
    added: diff.nodesAdded.map((node) => proposedById.get(node.id)!).filter(Boolean),
    removed: diff.nodesRemoved.map((node) => baseById.get(node.id)!).filter(Boolean),
    edited: diff.nodesChanged.flatMap((change) => {
      const before = baseById.get(change.id);
      const after = proposedById.get(change.id);
      if (!before || !after) return [];
      return [
        {
          before,
          after,
          changedParams: change.changedParams,
          renamed: change.nameChanged !== null,
          retyped: change.typeChanged !== null,
          noteChanged: change.noteChanged,
        },
      ];
    }),
    connectionsAdded: diff.connectionsAdded.map(connOf),
    connectionsRemoved: diff.connectionsRemoved.map(connOf),
  };
}

/** A node type as a person would read it, when nothing better is on hand.
 *  Callers that hold the manifests pass `typeName` instead — a real
 *  `display_name` beats a de-slugged id every time, and this only exists so a
 *  caller without manifests (a test, a plugin type nobody has loaded) still
 *  prints something legible rather than `tamtree.http_request`. */
export function typeLabel(type: string): string {
  const tail = type.includes('.') ? type.slice(type.lastIndexOf('.') + 1) : type;
  if (!tail) return type;
  return tail
    .split('_')
    .map((word) => (word ? word[0]!.toUpperCase() + word.slice(1) : word))
    .join(' ');
}

/** How a caller names a node type. Returning `undefined` falls back to
 *  `typeLabel` — a manifest that has not loaded must not blank the row. */
export type TypeNamer = (type: string) => string | undefined;

const listOf = (words: string[]): string =>
  words.length <= 1
    ? (words[0] ?? '')
    : `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]}`;

/** What an `update_node` row says under its title. Rename and retype are named
 *  outright — they are the two edits that change what the step *is* — and the
 *  rest are listed by param name, capped so one rewritten step cannot produce a
 *  row twelve keys long. */
function editDetail(edit: GraphComparison['edited'][number]): string | null {
  const parts: string[] = [];
  if (edit.retyped) parts.push(`type → ${typeLabel(edit.after.type)}`);
  if (edit.renamed) parts.push('renamed');
  const shown = edit.changedParams.slice(0, 3);
  if (shown.length > 0) {
    const extra = edit.changedParams.length - shown.length;
    parts.push(extra > 0 ? `${listOf(shown)} +${extra} more` : listOf(shown));
  }
  if (parts.length === 0 && edit.noteChanged) parts.push('note');
  return parts.length > 0 ? parts.join(' · ') : null;
}

/** `main` is the unremarkable port; naming it on every row would make the two
 *  rows that *are* remarkable — an `error` branch, an `if`'s `false` — stop
 *  standing out. */
const portSuffix = (connection: Connection): string | null => {
  const from = connection.from_port === 'main' ? null : connection.from_port;
  const to = connection.to_port === 'main' ? null : connection.to_port;
  if (!from && !to) return null;
  if (from && to) return `${from} → ${to}`;
  return from ? `from ${from}` : `into ${to}`;
};

/**
 * The turn's proposal as a list a person can decide about, in the order they
 * would read it: what appears, what changes, what goes, then the wiring, then
 * the flow's own settings.
 *
 * `settings` and `variables` are compared here rather than in `diff.ts`: the
 * version-history dialog that owns that module has never described them, and a
 * change list that silently dropped a settings edit would say "2 changes"
 * while applying three.
 */
export function changesBetween(
  base: FlowDefinition,
  proposed: FlowDefinition,
  typeName?: TypeNamer,
): ProposedChange[] {
  const name = (type: string) => typeName?.(type) ?? typeLabel(type);
  /* `diff.ts`'s `nodeLabel` falls back to the raw type, which is right for a
     module that refuses to know about manifests and wrong on a row a person
     reads: most steps have no `name` param at all (`tamtree.set` declares
     `fields` and `keep_only_set` and nothing else), so a list built on it
     would say "Edit tamtree.set". The type's display name is the fallback
     here. */
  const label = (node: NodeInstance): string => {
    const named = node.params?.name;
    return typeof named === 'string' && named.trim() ? named : name(node.type);
  };
  /* The type, unless the title is already the type — "Add No Operation" over
     "No Operation" is one fact printed twice. */
  const typeDetail = (node: NodeInstance): string | null =>
    label(node) === name(node.type) ? null : name(node.type);
  const comparison = compareGraphs(base, proposed);
  const changes: ProposedChange[] = [];

  for (const node of comparison.added) {
    changes.push({
      id: `add:${node.id}`,
      kind: 'add_node',
      title: `Add ${label(node)}`,
      detail: typeDetail(node),
      nodeIds: [node.id],
      ghost: true,
    });
  }
  for (const edit of comparison.edited) {
    changes.push({
      id: `edit:${edit.after.id}`,
      kind: 'update_node',
      title: `Edit ${label(edit.after)}`,
      detail: editDetail(edit),
      nodeIds: [edit.after.id],
      ghost: false,
    });
  }
  for (const node of comparison.removed) {
    changes.push({
      id: `remove:${node.id}`,
      kind: 'remove_node',
      title: `Remove ${label(node)}`,
      detail: typeDetail(node),
      nodeIds: [node.id],
      ghost: false,
    });
  }

  const labelFor = (nodeId: string): string => {
    const node =
      proposed.nodes.find((candidate) => candidate.id === nodeId) ??
      base.nodes.find((candidate) => candidate.id === nodeId);
    return node ? label(node) : nodeId;
  };
  const addedIds = new Set(comparison.added.map((node) => node.id));
  for (const connection of comparison.connectionsAdded) {
    changes.push({
      id: `connect:${edgeId(connection)}`,
      kind: 'add_connection',
      title: `Connect ${labelFor(connection.from_node)} → ${labelFor(connection.to_node)}`,
      detail: portSuffix(connection),
      nodeIds: [connection.from_node, connection.to_node],
      // Only a ghost when *both* ends are: an edge into an existing step is
      // reachable by selecting that step, which is the more useful click.
      ghost: addedIds.has(connection.from_node) && addedIds.has(connection.to_node),
    });
  }
  for (const connection of comparison.connectionsRemoved) {
    changes.push({
      id: `disconnect:${edgeId(connection)}`,
      kind: 'remove_connection',
      title: `Disconnect ${labelFor(connection.from_node)} → ${labelFor(connection.to_node)}`,
      detail: portSuffix(connection),
      nodeIds: [connection.from_node, connection.to_node],
      ghost: false,
    });
  }

  for (const extra of extraChanges(base, proposed)) {
    changes.push({
      id: extra,
      kind: 'settings',
      title: extra === 'settings' ? 'Change flow settings' : 'Change flow variables',
      detail: null,
      nodeIds: [],
      ghost: false,
    });
  }

  return changes;
}

/**
 * What the canvas draws for a pending proposal, against the graph as it stands
 * *now* — the live nodes and connections, not the ones the turn was composed
 * against. A node the user deleted since simply stops being marked.
 */
export function proposalOverlay(
  baseNodes: NodeInstance[],
  baseConnections: Connection[],
  proposed: ProposedGraph,
  baseExtras: FlowExtras = {},
): ProposalOverlay {
  const comparison = compareGraphs({ nodes: baseNodes, connections: baseConnections }, proposed);
  const nodes = new Map<string, NodeMark>();
  const edges = new Map<string, EdgeMark>();

  for (const node of comparison.added) nodes.set(node.id, 'added');
  for (const edit of comparison.edited) nodes.set(edit.after.id, 'edited');
  for (const node of comparison.removed) nodes.set(node.id, 'removed');
  for (const connection of comparison.connectionsAdded) edges.set(edgeId(connection), 'added');
  for (const connection of comparison.connectionsRemoved) edges.set(edgeId(connection), 'removed');

  return {
    nodes,
    edges,
    edits: new Map(comparison.edited.map((edit) => [edit.after.id, edit])),
    ghostNodes: comparison.added,
    /* Only the edges whose *ends* are both drawable. A connection into a ghost
       from a node the user has since deleted has nowhere to start, and React
       Flow drops an edge with a missing endpoint anyway — filtering here means
       the count and the drawing agree rather than the drawing quietly losing
       one. */
    extras: extraChanges(baseExtras, proposed),
    ghostEdges: comparison.connectionsAdded.filter(
      (connection) =>
        drawable(connection.from_node, baseNodes, comparison.added) &&
        drawable(connection.to_node, baseNodes, comparison.added),
    ),
  };
}

function drawable(nodeId: string, baseNodes: NodeInstance[], ghosts: NodeInstance[]): boolean {
  return (
    baseNodes.some((node) => node.id === nodeId) || ghosts.some((node) => node.id === nodeId)
  );
}

/** Nothing to decide about. A turn can legitimately land here — the model
 *  answered a question, or its edits cancelled out — and the panel says so
 *  rather than offering an Apply that would do nothing. */
export function isEmptyOverlay(overlay: ProposalOverlay): boolean {
  return overlay.nodes.size === 0 && overlay.edges.size === 0 && overlay.extras.length === 0;
}

/** What the propose bar counts, and what the card lists — one number by
 *  construction. */
export function overlayChangeCount(overlay: ProposalOverlay): number {
  return overlay.nodes.size + overlay.edges.size + overlay.extras.length;
}
