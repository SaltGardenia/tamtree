/**
 * What a run did to the *graph* — every tile's state and every edge's state,
 * decided in one pass, from one set of facts.
 *
 * A tile's state and its edges' state are the same problem twice. A tile that says `skipped` and an edge
 * into it that says `done` are not two bugs, they are one: two files inferring
 * the same thing from different inputs. So this module owns both, `FlowCanvas`
 * calls it once, and `TamtreeNode` / `DataEdge` render what they are told.
 * (`edge-run-state.ts` used to own half of it and is now a thin wrapper kept
 * for its port-label helper — see its header.)
 *
 * ## Measured, then inferred
 *
 * A step that ran is a **fact**: the wire says `running` / `succeeded` /
 * `failed`, and port counts say how many items left each of its ports. Everything
 * interesting on a canvas is about the steps that *didn't* run, and there the
 * wire says nothing at all — a never-run step and a step the run deliberately
 * went around are the same silence. Two things break that tie:
 *
 * - **The `ports` counts.** `{ true: 2, false: 0 }` is a measurement, not a guess:
 *   nothing went down `false`, so that edge is `skipped` and whatever it feeds
 *   will not run. This is the whole reason the counts exist.
 * - **The heuristic**, for runs recorded before the counts (`ports` absent): the source
 *   succeeded, the run is over, and the target never started. Weaker — it
 *   cannot tell a pruned branch from a step that simply never got scheduled —
 *   so it only speaks once the run is terminal. The "degraded, not broken".
 *
 * ## Why `skipped` and `blocked` are different edges but the same tile
 *
 * On an edge the distinction is real and worth drawing: `skipped` means the
 * branch was decided against (its source succeeded and chose elsewhere),
 * `blocked` means nothing ever reached this part of the graph. One is a
 * decision, the other is a casualty, and a person debugging a failed run needs
 * to know which they are looking at.
 *
 * On a **tile** it is not. Both would render as "won't run", and calling a tile
 * downstream of a failure `skipped` says the flow chose to go around it — which
 * is exactly the misreading this exists to prevent. So a tile is only `skipped`
 * when a branch decision caused it; a tile stranded by a failure stays `idle`,
 * which is what it renders today. The edge into it still says `blocked`, and
 * that is where the "why" belongs.
 */

import type { RunStatus } from '../types';

/** What a tile draws. A superset of `RunStatus` for measured steps, plus the
 *  two states the wire cannot report (see the header). */
export type TileRunState =
  | 'idle'
  /** The run is in flight and has not reached this step yet. */
  | 'queued'
  | 'running'
  /** An approval gate is parked here, waiting on a person. The engine
   *  records the step as `running` for the whole wait, so without a state of
   *  its own the one tile that is *not* executing looks the busiest. */
  | 'waiting'
  | 'succeeded'
  | 'failed'
  /** A branch decision went the other way: this step will not run. */
  | 'skipped';

/** What an edge draws. */
export type EdgeRunState =
  | 'idle'
  /** Feeds the step running right now — the marching dash. */
  | 'hot'
  /** Items measurably came down here (the per-port count). */
  | 'taken'
  /** The source finished and the target started, with no count to prove how
   *  much: the earlier heuristic, kept honest by having its own name. */
  | 'done'
  /** The source succeeded and chose elsewhere. A decision. */
  | 'skipped'
  /** Nothing ever reached this edge's source. A casualty, not a decision. */
  | 'blocked';

/** What is known about one step of *this* flow after (or during) a run.
 *  Assembled from the run's `run_steps` rows and the live SSE stream — see
 *  `useRunTree`'s `canvasFacts`. */
export interface NodeRunFact {
  status: RunStatus;
  /** The per-port split of `items_out`. `undefined` is *unmeasured* (an earlier
   *  run); a port missing from a present map is a measured zero, because the
   *  engine derives this from the same dict it prunes branches with. */
  ports?: Record<string, number>;
}

export interface RunGraphEdge {
  id: string;
  source: string;
  target: string;
  /** React Flow's handle id (`out-true`), or the bare port name. */
  sourceHandle?: string | null;
}

export interface RunGraphInput {
  nodeIds: string[];
  edges: RunGraphEdge[];
  /** Per-step facts, keyed by canvas node id. `undefined` — not merely empty —
   *  means there is no run to describe, and everything renders idle. */
  facts?: ReadonlyMap<string, NodeRunFact>;
  /** The run itself is still going. What separates `queued` (it is coming)
   *  from `idle` (nothing is coming). */
  inFlight: boolean;
  /** The node an approval gate has the run parked on, if any. Overrides
   *  that node's measured `running` — and only that node's. */
  waitingNodeId?: string | null;
}

export interface EdgeRun {
  state: EdgeRunState;
  /** How many items came down this port, when the run measured it. `undefined` is
   *  unmeasured and renders no pill; `0` is a measured nothing and does. */
  count?: number;
}

export interface RunGraph {
  nodes: Record<string, TileRunState>;
  edges: Record<string, EdgeRun>;
}

/** `out-true` → `true`. Mirrors `handlePort` in `convert.ts`. */
export function portOf(sourceHandle: string | null | undefined): string {
  if (!sourceHandle) return 'main';
  return sourceHandle.startsWith('out-') ? sourceHandle.slice(4) : sourceHandle;
}

/** The count the run measured for this edge's port, or `undefined` if the run
 *  predates port counts (or the source has not finished). */
function portCount(fact: NodeRunFact | undefined, sourceHandle: string | null | undefined): number | undefined {
  if (!fact?.ports) return undefined;
  return fact.ports[portOf(sourceHandle)] ?? 0;
}

export function runGraph({ nodeIds, edges, facts, inFlight, waitingNodeId }: RunGraphInput): RunGraph {
  const nodes: Record<string, TileRunState> = {};
  const edgeStates: Record<string, EdgeRun> = {};

  if (!facts || (facts.size === 0 && !inFlight)) {
    for (const id of nodeIds) nodes[id] = 'idle';
    for (const edge of edges) edgeStates[edge.id] = { state: 'idle' };
    return { nodes: nodes, edges: edgeStates };
  }

  const incoming = new Map<string, RunGraphEdge[]>();
  for (const edge of edges) {
    const list = incoming.get(edge.target);
    if (list) list.push(edge);
    else incoming.set(edge.target, [edge]);
  }

  /* Two propagating sets, to a fixpoint rather than in topological order: a
     canvas may contain a cycle (a loop step wired back on itself), and a topo
     sort would have to decide what to do with one. A fixpoint simply never
     concludes anything about a node inside a cycle, which is the correct
     answer — nothing measured it and nothing decided against it.

     `pruned` = a branch decision went elsewhere (tile: skipped).
     `stranded` = nothing ever got here (tile: idle, edge: blocked). */
  const pruned = new Set<string>();
  const stranded = new Set<string>();

  for (let pass = 0; pass < nodeIds.length + 1; pass += 1) {
    let changed = false;
    for (const id of nodeIds) {
      if (facts.has(id) || pruned.has(id) || stranded.has(id)) continue;
      const feeds = incoming.get(id);
      if (!feeds || feeds.length === 0) continue;
      let allDead = true;
      let anyPruned = false;
      for (const edge of feeds) {
        const verdict = deadness(edge, facts, pruned, stranded, inFlight);
        if (verdict === 'live') {
          allDead = false;
          break;
        }
        if (verdict === 'pruned') anyPruned = true;
      }
      if (!allDead) continue;
      /* A node reached only by pruned branches was decided against; one reached
         only by stranded ones is collateral. Mixed counts as pruned: a decision
         was made about at least one route in, and "the flow went the other way"
         is the more useful of the two things to say. */
      (anyPruned ? pruned : stranded).add(id);
      changed = true;
    }
    if (!changed) break;
  }

  for (const id of nodeIds) {
    const fact = facts.get(id);
    if (fact) {
      nodes[id] = id === waitingNodeId ? 'waiting' : tileFromStatus(fact.status);
      continue;
    }
    if (pruned.has(id)) nodes[id] = 'skipped';
    else if (stranded.has(id)) nodes[id] = 'idle';
    else nodes[id] = inFlight ? 'queued' : 'idle';
  }

  for (const edge of edges) {
    edgeStates[edge.id] = edgeRun(edge, facts, pruned, stranded, inFlight);
  }

  return { nodes, edges: edgeStates };
}

/** A measured step's wire status, as a tile state. Exported for the fallback a
 *  tile uses when nothing handed it a graph verdict (a synthetic node, a test):
 *  the old behaviour exactly, rather than a cast that would quietly let
 *  `stale` through as a tile state it is not. */
export function tileFromStatus(status: RunStatus): TileRunState {
  switch (status) {
    case 'running':
      return 'running';
    case 'succeeded':
      return 'succeeded';
    case 'failed':
      return 'failed';
    case 'skipped':
      return 'skipped';
    default:
      // `idle` and `stale` are both "this row says nothing about a run".
      return 'idle';
  }
}

type Deadness = 'live' | 'pruned' | 'stranded';

/** Whether anything can still come down this edge, and if not, whose fault. */
function deadness(
  edge: RunGraphEdge,
  facts: ReadonlyMap<string, NodeRunFact>,
  pruned: Set<string>,
  stranded: Set<string>,
  inFlight: boolean,
): Deadness {
  if (pruned.has(edge.source)) return 'pruned';
  if (stranded.has(edge.source)) return 'stranded';
  const fact = facts.get(edge.source);
  if (!fact) return 'live';
  if (fact.status === 'failed') return 'stranded';
  if (fact.status === 'skipped') return 'pruned';
  if (fact.status !== 'succeeded') return 'live';

  const count = portCount(fact, edge.sourceHandle);
  if (count !== undefined) return count === 0 ? 'pruned' : 'live';
  /* Pre-S2: no counts to read. The source succeeded, so the only evidence left
     is whether the target ever started — and that is only evidence once the run
     is over, because during a run "hasn't started yet" is the normal state of
     every step ahead of the frontier. */
  if (inFlight) return 'live';
  return facts.has(edge.target) ? 'live' : 'pruned';
}

function edgeRun(
  edge: RunGraphEdge,
  facts: ReadonlyMap<string, NodeRunFact>,
  pruned: Set<string>,
  stranded: Set<string>,
  inFlight: boolean,
): EdgeRun {
  const source = facts.get(edge.source);
  const count = portCount(source, edge.sourceHandle);
  /* `hot` outranks everything: whatever this edge's history, the step it feeds
     is running *now*, and that is the line the eye should follow. */
  if (facts.get(edge.target)?.status === 'running') return { state: 'hot', count };

  const verdict = deadness(edge, facts, pruned, stranded, inFlight);
  if (verdict === 'stranded') return { state: 'blocked' };
  if (verdict === 'pruned') return { state: 'skipped', count };
  if (source?.status !== 'succeeded') return { state: 'idle', count };
  /* The source succeeded and this port carried something. `taken` when
     the run measured it, `done` when it did not and the target starting is all the
     proof there is. */
  if (count !== undefined) return { state: 'taken', count };
  return facts.has(edge.target) ? { state: 'done' } : { state: 'idle' };
}

/**
 * The steps a branch decision went around, which have **no row at all**.
 *
 * `run_steps` holds nothing for a step that never ran, so the tree simply
 * omitted them and silently disagreed with the canvas, which *does* paint them:
 * this module already decides `skipped` vs `blocked` over the whole graph, and
 * has done since. So the tree reuses that verdict rather than inferring
 * its own — one rule, one place, and no way for the two surfaces to reach
 * different conclusions about the same run.
 *
 * `because` names the steps that **ran** and whose decision pruned this one,
 * found by walking upstream through pruned edges until a measured step is
 * reached. That is what turns "skipped" into an answer: *parity ran and sent
 * nothing this way*. The tree uses it for placement too — a synthesised row
 * belongs immediately after the last row of the step that decided against it.
 *
 * Only `skipped` nodes qualify, never `idle` ones: a step stranded by a failure
 * upstream was not decided against, and saying it "never ran" as though the
 * flow had chosen that is the misreading this module's header exists to
 * prevent. Top level only — a step inside a sub-flow would need that child
 * flow's definition at the version it ran, which the editor does not hold.
 */
export interface SkippedStepRow {
  /** The canvas node that never ran. */
  nodeId: string;
  /** The upstream steps that ran and whose branch went elsewhere, nearest
   *  first. Empty only if the graph is malformed — a pruned node always has a
   *  measured step behind it somewhere. */
  because: string[];
}

export function skippedStepRows(
  graph: RunGraph,
  edges: readonly RunGraphEdge[],
  facts: ReadonlyMap<string, NodeRunFact>,
): SkippedStepRow[] {
  const incoming = new Map<string, RunGraphEdge[]>();
  for (const edge of edges) {
    const list = incoming.get(edge.target);
    if (list) list.push(edge);
    else incoming.set(edge.target, [edge]);
  }

  const rows: SkippedStepRow[] = [];
  for (const [nodeId, state] of Object.entries(graph.nodes)) {
    if (state !== 'skipped' || facts.has(nodeId)) continue;
    rows.push({ nodeId, because: ranAncestors(nodeId, incoming, facts) });
  }
  return rows;
}

/**
 * The nearest upstream steps that actually ran, breadth-first.
 *
 * Breadth-first because "nearest" is the useful answer — a chain of three
 * skipped steps should all blame the branch that pruned them, not the trigger
 * at the top of the flow. `seen` also makes a cycle terminate, which a canvas
 * can contain (a loop wired back on itself).
 */
function ranAncestors(
  start: string,
  incoming: ReadonlyMap<string, RunGraphEdge[]>,
  facts: ReadonlyMap<string, NodeRunFact>,
): string[] {
  const seen = new Set<string>([start]);
  const queue = [start];
  const found: string[] = [];
  while (queue.length > 0) {
    const current = queue.shift() as string;
    for (const edge of incoming.get(current) ?? []) {
      if (seen.has(edge.source)) continue;
      seen.add(edge.source);
      if (facts.has(edge.source)) found.push(edge.source);
      else queue.push(edge.source);
    }
  }
  return found;
}
