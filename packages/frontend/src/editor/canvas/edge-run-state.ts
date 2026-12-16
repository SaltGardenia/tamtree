/**
 * The edge's port label.
 *
 * ⚠ **`edgeRunState` moved.** What a run has done to an edge is now decided in
 * [`run-graph.ts`](./run-graph.ts), alongside what it has done to every tile,
 * because they were the same inference computed twice from different inputs —
 * which is precisely how the edges and the tiles came to tell different stories
 * about one run. The canvas also needs a whole-graph answer that a per-edge function
 * cannot give: whether an edge is `skipped` (its source chose elsewhere) or
 * `blocked` (nothing ever reached its source) depends on what happened three
 * steps upstream.
 *
 * What is left here is the one thing that was never about the run at all.
 */

/** The chip an edge carries, or undefined. `main` is the default port and
 *  naming it on every edge would be noise; anything else is a real choice the
 *  flow made (an If's `true`/`false`, a Switch's case) and belongs on canvas. */
export function edgePortLabel(sourceHandle: string | null | undefined): string | undefined {
  if (!sourceHandle) return undefined;
  const name = sourceHandle.startsWith('out-') ? sourceHandle.slice(4) : sourceHandle;
  return name && name !== 'main' ? name : undefined;
}
