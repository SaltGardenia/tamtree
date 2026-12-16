/**
 * delete-heal — keep a chain joined when a step in the middle of it is deleted.
 *
 * Deleting a step used to take every connection touching it along with it, so
 * removing the middle of `A → B → C` left `A` and `C` as two unrelated pieces
 * and the user had to find the hidden ports and draw the line again. Replacing
 * a step — delete it, add another — was therefore three gestures where it
 * should be two, and the moment in between showed a broken workflow nobody had
 * asked for.
 *
 * The rule is n8n's, and deliberately narrow: a deleted step is bridged only
 * when it has exactly one connection into its `main` input and exactly one
 * out of its `main` output. Anything else — a fan-in, a fan-out, an If whose
 * branches leave from `true`/`false` — has no single obvious answer, and a
 * guessed connection is worse than a missing one because it runs. Connections
 * on other ports (an `error` branch, `ai_*` attachments) do not count either
 * way: they go with the step, as they always did.
 *
 * A run of consecutive deleted steps contracts to one bridge: deleting `B` and
 * `C` out of `A → B → C → D` joins `A → D`, whatever order they are visited
 * in, because each bridge is made against the edges the previous one left.
 *
 * Pure over the edge array, like `edge-insert.ts` and `edge-reconnect.ts`.
 */

import type { Edge } from '@xyflow/react';

import { dataEdge } from './canvas/edge-insert';

const IN_MAIN = 'in-main';
const OUT_MAIN = 'out-main';

interface Link {
  source: string;
  sourceHandle: string;
  target: string;
  targetHandle: string;
}

const key = (link: Link) =>
  `${link.source}\u0000${link.sourceHandle}\u0000${link.target}\u0000${link.targetHandle}`;

const portName = (handle: string, prefix: 'out-' | 'in-') =>
  handle.startsWith(prefix) ? handle.slice(prefix.length) : handle;

/**
 * The connections to add after `deleted` are removed, so the chains running
 * through them stay joined. Never returns an edge that already exists, one
 * that touches a deleted step, or one from a step to itself.
 */
export function bridgeEdges(edges: readonly Edge[], deleted: ReadonlySet<string>): Edge[] {
  if (deleted.size === 0) return [];
  const original = new Set<string>();
  let working: Link[] = [];
  for (const edge of edges) {
    const link = {
      source: edge.source,
      sourceHandle: edge.sourceHandle ?? OUT_MAIN,
      target: edge.target,
      targetHandle: edge.targetHandle ?? IN_MAIN,
    };
    original.add(key(link));
    working.push(link);
  }

  for (const id of deleted) {
    const into = working.filter((link) => link.target === id && link.targetHandle === IN_MAIN);
    const outOf = working.filter((link) => link.source === id && link.sourceHandle === OUT_MAIN);
    const rest = working.filter((link) => link.source !== id && link.target !== id);
    if (into.length === 1 && outOf.length === 1) {
      const bridge = {
        source: into[0].source,
        sourceHandle: into[0].sourceHandle,
        target: outOf[0].target,
        targetHandle: outOf[0].targetHandle,
      };
      const loop = bridge.source === bridge.target || bridge.source === id || bridge.target === id;
      if (!loop && !rest.some((link) => key(link) === key(bridge))) rest.push(bridge);
    }
    working = rest;
  }

  return working
    .filter((link) => !original.has(key(link)))
    .filter((link) => !deleted.has(link.source) && !deleted.has(link.target))
    .map((link) =>
      dataEdge(
        link.source,
        portName(link.sourceHandle, 'out-'),
        link.target,
        portName(link.targetHandle, 'in-'),
      ),
    );
}
