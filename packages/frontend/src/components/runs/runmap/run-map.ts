/**
 * The run as a picture, and what that picture is made of.
 *
 * **The map draws the canvas the author drew.** The plan assumed this phase needed
 * a layout pass, on the grounds that the prototype's left-to-right flexbox
 * strip breaks on the first `If`; the answer it reached for was the editor's
 * React Flow layout, read-only. That is what this is — and the layout pass
 * turned out not to exist, because **a published version's stored definition
 * keeps every node's `position`**. The author already placed these boxes. A map
 * that re-derived their arrangement would be drawing a different picture from
 * the one the person who wrote the workflow remembers, which is the opposite of
 * the second principle.
 *
 * So this module is a translation, not a layout: the executed definition plus
 * `run-graph.ts`'s verdicts, turned into cards and links a renderer can draw.
 * Every judgement in it is borrowed — `runGraph` for what the run did to each
 * step and each edge, `tileFor` (at the component) for the colour — because the
 * moment either is re-derived here the map and the canvas start telling
 * different stories about one run. That is the rule, and it is the same bug
 *  were written to fix one level down.
 *
 * What is genuinely this map's own is the **connector label**: how many items
 * crossed. The canvas has never printed one — it is a picture of a workflow,
 * and this is a picture of a run.
 */

import type { EdgeRun, EdgeRunState, RunGraph, TileRunState } from '../../../editor/run/run-graph';
import { TILE_SIZE } from '../../../editor/canvas/tiles';
import type { Connection, FlowDefinition, NodeManifest, PortSpec } from '../../../editor/types';
import { statusWord, type RunOverallStatus } from '../runtree/run-detail';
import { delegateEdgeId } from '../../../editor/members/members-projection';
import type { CrewMapOverlay } from './crew-map';

/** One card on the map: everything drawing it needs and nothing about React
 *  Flow, so the rules below can be tested without a renderer. */
export interface RunMapCard {
  id: string;
  /** The name for this step. The caller resolves it, the same way the tree
   *  does, so the two surfaces cannot name one step two ways. */
  name: string;
  type: string;
  manifest?: NodeManifest;
  state: TileRunState;
  /** How many passes a loop step ran, for the `3 passes` chip. Absent for
   *  every other kind of step, and for a loop that never started. */
  passes?: number;
  /** How long this step took. The one number a picture of an *execution* can
   *  give that a picture of a workflow cannot — and, like `passes`, read off
   *  the tree rather than counted again here. `undefined` for a step that
   *  never ran, and for a run old enough not to have recorded one. */
  durationMs?: number;
  position: { x: number; y: number };
  /**
   * The ports this step's connections actually land on, in the manifest's own
   * order — **not** every port the manifest declares.
   *
   * The map draws one `PortHandle` per entry, at the canvas's own
   * `offsetPercent` spread, which is what makes a gate's `approved` and
   * `rejected` leave from two different pixels instead of sharing a trunk and
   * reading as one line that forks later. It is also what every edge is
   * anchored to (`out-<port>` / `in-<port>`, the ids `convert.ts` uses), and
   * React Flow silently drops an edge whose handle does not exist.
   *
   * Read off the **connections** rather than off the manifest for exactly that
   * reason: a manifest that has not loaded — `/api/node-types` is a separate
   * fetch, and an unknown plugin type never resolves — would leave a map of
   * tiles with no lines between them. The definition always knows which ports
   * its own connections use. The manifest, when there is one, decides the *order*
   * and the *type*, so the two surfaces spread the same ports the same way and
   * an `error` branch keeps its own accent. Without one a port is assumed to be
   * `main`, which is what an unknown step's connections overwhelmingly are.
   */
  inPorts: PortSpec[];
  outPorts: PortSpec[];
  /** Set on a crew member's tile, which is not a node of the definition. */
  member?: { asked: number };
}

export interface RunMapLink {
  id: string;
  source: string;
  target: string;
  /** The port's own name where it is a choice the flow made — `true`,
   *  `rejected` — and nothing for `main`, which every edge would carry.
   *  What the reader sees; `sourcePort` is what the edge is anchored to. */
  port?: string;
  /** The handles this connection runs between, always spelled out — the same
   *  `out-<port>`/`in-<port>` ids `convert.ts` gives the canvas's edges, and
   *  the reason a branching step's two lines leave from two pixels. React Flow
   *  drops an edge whose named handle does not exist, so `runMapCards` derives
   *  the node's handles from these same connections. */
  sourcePort: string;
  targetPort: string;
  state: EdgeRunState;
  /**
   * How many items came down this port, when the run measured it — the
   * canvas's own `EdgeRun.count`, carried through untouched.
   *
   * It used to be a **formatted string** here (`42 items`, `0 items`, `not
   * yet`) plus a `tone` to colour it by, because this module drew the map's
   * connectors itself. It no longer draws them: the map mounts the editor's
   * `DataEdge`, which already turns a count into a chip and already knows that
   * `0` is a measured nothing worth printing and `undefined` is an absence
   * worth saying nothing about. Formatting the number here and then handing it
   * to a component that formats numbers is how the two surfaces drifted the
   * first time.
   */
  count?: number;
}

export interface RunMapInput {
  definition: Pick<FlowDefinition, 'nodes' | 'connections'>;
  graph: RunGraph;
  /** How many passes each loop step ran, keyed by node id — the tree already
   *  counted them, so the map does not count them again. */
  passes?: ReadonlyMap<string, number>;
  /** How long each top-level step took, keyed by node id. Same seam and same
   *  reason as `passes`: the tree rolled a loop's passes and a sub-flow's rows
   *  into one duration per step, and a second sum here is a second answer. */
  durations?: ReadonlyMap<string, number>;
  manifestOf?: (type: string) => NodeManifest | undefined;
  nameOf: (nodeId: string) => string;
  /** A crew's members, drawn beside its lead. See `crew-map.ts`. */
  crew?: CrewMapOverlay | null;
}

/** A crew member as a port: one way in, from the lead. */
const MAIN_PORT: PortSpec = { name: 'main', type: 'main', required: false };

/** The same id `convert.ts` gives an edge, so a lookup in `graph.edges` finds
 *  the verdict the canvas painted from. Duplicated deliberately rather than
 *  imported: `convert.ts` is the editor's React Flow adapter and this module
 *  is meant to stay free of it. If the shape ever changes, this comment is
 *  where the second copy is. */
function linkId(connection: Connection): string {
  const { from_node, from_port, to_node, to_port } = connection;
  return `${from_node}.${from_port}->${to_node}.${to_port}`;
}

/**
 * The one adjustment made to the author's arrangement, and the reason it is not
 * a layout after all.
 *
 * A step occupies `NODE_SLOT_W` — 170px, the width of the **name** under the
 * tile rather than of the 60px tile itself, which is the canvas's own number
 * and the whole reason it is bigger than `TILE_SIZE`. At the canvas's own 200px
 * pitch that leaves 30px between steps, and the connector's `1 item` is wider
 * than that, so the label lands on top of the steps it sits between. The
 * browser showed exactly that.
 *
 * The canvas has no such problem because it draws no connector labels. This is
 * a picture of a run, and the label is the one thing on it that is genuinely
 * the map's own.
 *
 * Scaling the whole picture would change nothing: `fitView` zooms to fit, so a
 * uniform scale is undone the moment it is applied. Only the **ratio** of slot
 * width to spacing matters, and only the horizontal axis is under pressure. So
 * x alone is stretched, by the factor that restores a readable gap:
 * 170 + 130 = 1.5 × 200.
 *
 * (It was written for a 168px card, before the map adopted the canvas's tile —
 * within 2px of `NODE_SLOT_W`, which is why the number did not have to move.)
 *
 * Order, alignment and column structure all survive an affine scale, so this is
 * still the arrangement the author made. What it is not is a layout algorithm
 * deciding where things go.
 */
export const MAP_X_SCALE = 1.5;

/**
 * Which ports a node's connections use, ordered the way the canvas orders
 * them: the manifest's declaration order first, then anything used that the
 * manifest does not declare (a definition written against an older version of
 * a step). Deduplicated — two edges may leave the same port.
 */
function portsInUse(
  used: readonly string[],
  declared: readonly PortSpec[] | undefined,
): PortSpec[] {
  const seen = new Set(used);
  const ordered = (declared ?? []).filter((port) => seen.has(port.name));
  const named = new Set(ordered.map((port) => port.name));
  const extra = [...seen]
    .filter((name) => !named.has(name))
    .map((name) => ({ name, type: 'main' as const, required: false }));
  return [...ordered, ...extra];
}

export function runMapCards(input: RunMapInput): RunMapCard[] {
  const inUse = new Map<string, { in: string[]; out: string[] }>();
  const slot = (id: string) => {
    const found = inUse.get(id) ?? { in: [], out: [] };
    inUse.set(id, found);
    return found;
  };
  for (const connection of input.definition.connections) {
    slot(connection.from_node).out.push(connection.from_port);
    slot(connection.to_node).in.push(connection.to_port);
  }
  // The lead's lines to its members leave from `main`, and React Flow drops an
  // edge whose handle the node does not draw.
  if (input.crew?.members.length) slot(input.crew.leadId).out.push('main');

  const steps = input.definition.nodes.map((node) => {
    const manifest = input.manifestOf?.(node.type);
    const used = inUse.get(node.id) ?? { in: [], out: [] };
    return {
    id: node.id,
    name: input.nameOf(node.id),
    type: node.type,
    manifest,
    state: input.graph.nodes[node.id] ?? 'idle',
    passes: input.passes?.get(node.id),
    durationMs: input.durations?.get(node.id),
    inPorts: portsInUse(used.in, manifest?.inputs),
    outPorts: portsInUse(used.out, manifest?.outputs),
    position: { x: node.position[0] * MAP_X_SCALE, y: node.position[1] },
    };
  });
  const members = (input.crew?.members ?? []).map((member) => ({
    id: member.id,
    name: member.name,
    type: 'crew_member',
    state: input.graph.nodes[member.id] ?? 'idle',
    durationMs: member.durationMs,
    member: { asked: member.asked },
    inPorts: [MAIN_PORT],
    outPorts: [],
    position: { x: member.position.x * MAP_X_SCALE, y: member.position.y },
  }));
  return [...steps, ...members];
}

/**
 * What one card occupies vertically: the 60px tile plus the label hung under
 * it — 10px of air, a 13px name on a 1.25 line box, 2px, and an 11px second
 * line. Not measured from the DOM, because the number is wanted *before* the
 * map renders, to decide how tall a box to render it into.
 */
export const MAP_CARD_H = TILE_SIZE + 46;

/**
 * The height of the drawn map, in canvas units — the panel's size, not a
 * layout.
 *
 * The map's box used to be `clamp(240px,36vh,420px)`, a measure of the
 * *window*. A picture's size has nothing to do with the window: a five-step
 * run in a straight line is 106 units tall, `fitView` centred it in 360px of
 * panel, and two thirds of the region was dotted background. The design's
 * `.map-wrap` is content-sized and its map is about 200px for a six-step run.
 *
 * The caller still clamps: a floor, because a one-step run should not draw a
 * letterbox, and a ceiling, because a forty-lane flow should scroll rather
 * than own the page.
 */
export function mapContentHeight(cards: readonly RunMapCard[]): number {
  if (!cards.length) return MAP_CARD_H;
  let top = Infinity;
  let bottom = -Infinity;
  for (const card of cards) {
    top = Math.min(top, card.position.y);
    bottom = Math.max(bottom, card.position.y);
  }
  return bottom - top + MAP_CARD_H;
}

export function runMapLinks(input: RunMapInput): RunMapLink[] {
  const links = input.definition.connections.map((connection) => {
    const id = linkId(connection);
    const edge: EdgeRun = input.graph.edges[id] ?? { state: 'idle' };
    return {
      id,
      source: connection.from_node,
      target: connection.to_node,
      port: connection.from_port === 'main' ? undefined : connection.from_port,
      sourcePort: connection.from_port,
      targetPort: connection.to_port,
      state: edge.state,
      count: edge.count,
    };
  });
  const crew = input.crew;
  if (!crew) return links;
  /* The lead's line to each member says how often it was asked. Not a
     count of items, so it rides as the line's label rather than `count`. */
  const delegations = crew.members.map((member, index): RunMapLink => {
    const state: EdgeRunState =
      input.graph.nodes[member.id] === 'running' ? 'hot' : member.asked > 0 ? 'done' : 'idle';
    return {
      id: delegateEdgeId(crew.leadId, index),
      source: crew.leadId,
      target: member.id,
      port: member.asked > 0 ? `asked ${member.asked}×` : undefined,
      sourcePort: 'main',
      targetPort: 'main',
      state,
    };
  });
  return [...links, ...delegations];
}

/**
 * A card's state in the run's own words — the set, not a second one.
 *
 * `TileRunState` is the canvas's vocabulary for a *tile*; `statusWord` owns the
 * words a reader sees. Mapping between them here rather than writing seven new
 * strings is the whole point: change what the badge on `/runs` says and this
 * changes with it. `idle` is the one that needs the run's own state to answer —
 * *Queued* while the run is in flight, *Didn't run* once it is over — which is
 * exactly the split `statusWord` was given `runFinished` for.
 */
export function cardStateWord(state: TileRunState, runFinished: boolean): string {
  const asRun: Record<TileRunState, RunOverallStatus> = {
    idle: 'idle',
    /* Also `idle`, and not a mistake: `queued` is not a run status at all —
       `statusWord` reads *"nothing has run here"* and lets `runFinished` decide
       whether that is a promise (`Queued`) or a fact (`Didn't run`). A tile is
       only ever `queued` while the run is in flight, so the two agree. */
    queued: 'idle',
    running: 'running',
    waiting: 'awaiting_human',
    succeeded: 'succeeded',
    failed: 'failed',
    skipped: 'skipped',
  };
  return statusWord(asRun[state], runFinished);
}

/**
 * How many passes each loop step ran, from the tree the page already built.
 *
 * Read off the model rather than counted from `run_steps` again: the tree is
 * the thing that decided what a pass *is* (`run-tree.ts` splits a loop into the
 * loop and its passes for exactly this reason), and a second count would be a
 * second answer waiting to disagree with it. Top level only — a loop inside a
 * sub-flow has no card on this map to carry a chip.
 */
export function loopPasses(root: { children?: readonly { kind: string; path: string; children?: readonly unknown[] }[] } | null): Map<string, number> {
  const out = new Map<string, number>();
  for (const child of root?.children ?? []) {
    if (child.kind === 'loop') out.set(child.path, (child.children ?? []).length);
  }
  return out;
}

/**
 * How long each top-level step took, from the same tree.
 *
 * Off the model for the same reason as `loopPasses`: the tree is what decided
 * that a loop's forty passes are one step and that a sub-flow's twelve rows are
 * one step, and it rolled their durations up accordingly (`finalize`). Summing
 * `run_steps` again here would give a different number for exactly the rows a
 * reader is most likely to be looking at.
 *
 * Top level only — a step inside a sub-flow has no tile on this map to print a
 * duration under.
 */
export function stepDurations(
  root: { children?: readonly { path: string; durationMs?: number }[] } | null,
): Map<string, number> {
  const out = new Map<string, number>();
  for (const child of root?.children ?? []) {
    if (child.durationMs !== undefined) out.set(child.path, child.durationMs);
  }
  return out;
}
