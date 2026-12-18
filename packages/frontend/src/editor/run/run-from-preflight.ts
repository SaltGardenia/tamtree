/**
 * Run-from-here preflight — the earlier steps a "Run from here" will run
 * first, known before the button is pressed.
 *
 * A partial run executes the selected step and everything after it. A step
 * feeding that set with a pin is not run (its pin is the data); one without a
 * pin is run first, and so on back until a pin or the trigger
 * (`upstream_to_run` in `tamtree_engine/graph.py`). Those earlier steps can
 * send an email or call an API, so the footer names them before the press
 * rather than letting a "test this step" quietly do more than that.
 *
 * It mirrors the engine's rule step for step, because a notice that disagrees
 * with what the run does is worse than none:
 *
 * - only **data edges** count — the source's output port is `main` or `error`,
 *   or unknown (so its error still surfaces); an Agent's model or tool
 *   attachment is not something the run waits on;
 * - an **empty pin** is no pin;
 * - a `$node("…")` reference in a step's params counts as an edge from the
 *   named step (`node_refs`), unless that step is the start or after it.
 *
 * The engine stays the authority. This only decides what the footer says.
 */

import type { NodeManifest, PinnedData } from '../types';

const DATA_PORT_TYPES = new Set(['main', 'error']);

export interface PreflightEdge {
  source: string;
  target: string;
  sourceHandle?: string | null;
}

function outputPort(handle: string | null | undefined): string {
  if (!handle) return 'main';
  return handle.startsWith('out-') ? handle.slice('out-'.length) : handle;
}

const NODE_REF = /\$node\(\s*(["'])(.+?)\1/g;

/** The step names `value` reads with `$node("…")`, through nested params. */
export function nodeRefs(value: unknown, into: Set<string> = new Set()): Set<string> {
  if (typeof value === 'string') {
    for (const match of value.matchAll(NODE_REF)) into.add(match[2]);
  } else if (Array.isArray(value)) {
    for (const item of value) nodeRefs(item, into);
  } else if (value !== null && typeof value === 'object') {
    for (const item of Object.values(value)) nodeRefs(item, into);
  }
  return into;
}

/** The run's data graph: only data edges (see the module note), both ways. */
function dataGraph(
  nodeTypes: ReadonlyMap<string, string>,
  manifests: ReadonlyMap<string, NodeManifest>,
  edges: readonly PreflightEdge[],
): { incoming: Map<string, string[]>; outgoing: Map<string, string[]> } {
  const outgoing = new Map<string, string[]>();
  const incoming = new Map<string, string[]>();
  for (const edge of edges) {
    if (!nodeTypes.has(edge.source) || !nodeTypes.has(edge.target)) continue;
    const type = nodeTypes.get(edge.source);
    const port = (type ? manifests.get(type) : undefined)?.outputs.find(
      (spec) => spec.name === outputPort(edge.sourceHandle),
    );
    if (port !== undefined && !DATA_PORT_TYPES.has(port.type)) continue;
    outgoing.set(edge.source, [...(outgoing.get(edge.source) ?? []), edge.target]);
    incoming.set(edge.target, [...(incoming.get(edge.target) ?? []), edge.source]);
  }
  return { incoming, outgoing };
}

/** Ids of every step `startId` depends on — data edges and `$node("…")`
 *  references, walked all the way back, pins included — sorted. The send
 *  plan's "Live up to here" is this set plus the step itself. */
export function upstreamOf(
  startId: string,
  nodeTypes: ReadonlyMap<string, string>,
  manifests: ReadonlyMap<string, NodeManifest>,
  edges: readonly PreflightEdge[],
  params: ReadonlyMap<string, unknown> = new Map(),
): string[] {
  const { incoming } = dataGraph(nodeTypes, manifests, edges);
  const sources = (id: string) => [
    ...(incoming.get(id) ?? []),
    ...[...nodeRefs(params.get(id))].filter((ref) => ref !== id && nodeTypes.has(ref)),
  ];
  const upstream = new Set<string>();
  const frontier = sources(startId);
  while (frontier.length > 0) {
    const id = frontier.pop()!;
    if (id === startId || upstream.has(id)) continue;
    upstream.add(id);
    frontier.push(...sources(id));
  }
  return [...upstream].sort();
}

/** Ids of every step that uses `startId`'s output — data edges and
 *  `$node("…")` references, walked all the way forward — sorted. The mirror
 *  of `upstreamOf`: what a change to `startId`'s output reaches.
 * */
export function downstreamReaders(
  startId: string,
  nodeTypes: ReadonlyMap<string, string>,
  manifests: ReadonlyMap<string, NodeManifest>,
  edges: readonly PreflightEdge[],
  params: ReadonlyMap<string, unknown> = new Map(),
): string[] {
  const { outgoing } = dataGraph(nodeTypes, manifests, edges);
  const readers = new Map<string, string[]>();
  for (const [id, value] of params) {
    for (const ref of nodeRefs(value)) {
      if (ref !== id && nodeTypes.has(ref)) readers.set(ref, [...(readers.get(ref) ?? []), id]);
    }
  }
  const targets = (id: string) => [...(outgoing.get(id) ?? []), ...(readers.get(id) ?? [])];
  const downstream = new Set<string>();
  const frontier = targets(startId);
  while (frontier.length > 0) {
    const id = frontier.pop()!;
    if (id === startId || downstream.has(id)) continue;
    downstream.add(id);
    frontier.push(...targets(id));
  }
  return [...downstream].sort();
}

/** Ids of the upstream steps a run from `startId` runs first — no pin, walked
 *  back from the steps feeding the run, stopping at pins — sorted. */
export function stepsRunFirst(
  startId: string,
  nodeTypes: ReadonlyMap<string, string>,
  manifests: ReadonlyMap<string, NodeManifest>,
  edges: readonly PreflightEdge[],
  pinned: PinnedData,
  params: ReadonlyMap<string, unknown> = new Map(),
): string[] {
  const isPinned = (id: string) => Boolean(pinned[id]?.length);
  const { incoming, outgoing } = dataGraph(nodeTypes, manifests, edges);

  // The start step and everything after it: these run anyway.
  const included = new Set([startId]);
  const queue = [startId];
  for (let head = 0; head < queue.length; head += 1) {
    for (const next of outgoing.get(queue[head]) ?? []) {
      if (included.has(next)) continue;
      included.add(next);
      queue.push(next);
    }
  }

  // A step's `$node("…")` references are sources too, except ones into the
  // run's own steps (they run anyway, after the start).
  for (const [id, value] of params) {
    for (const ref of nodeRefs(value)) {
      if (ref === id || included.has(ref) || !nodeTypes.has(ref)) continue;
      incoming.set(id, [...(incoming.get(id) ?? []), ref]);
    }
  }

  // Back from every step feeding that set, through the ones with no pin.
  const upstream = new Set<string>();
  const frontier = [...included]
    .flatMap((id) => incoming.get(id) ?? [])
    .filter((id) => !included.has(id) && !isPinned(id));
  while (frontier.length > 0) {
    const id = frontier.pop()!;
    if (upstream.has(id) || included.has(id)) continue;
    upstream.add(id);
    frontier.push(...(incoming.get(id) ?? []).filter((source) => !isPinned(source)));
  }
  return [...upstream].sort();
}
