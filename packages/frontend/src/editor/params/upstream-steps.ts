/** Which steps' data the selected step can reach — the "Insert data" order.
 *
 *  *Every* ancestor, not just the direct input: a pill is `$node("id")`, and at
 *  runtime that reads any earlier step's main output (the engine's
 *  `_load_node_items` keys every node that has produced items), so the menu
 *  that writes the reference must reach as far as the runtime resolves it. The
 *  fields an author wants are usually the trigger's, and the trigger is rarely
 *  the step next door — in `trigger → set → gate`, offering the gate only the
 *  set step's (unknown) shape was the schema pipeline hiding its best source.
 *
 *  Breadth-first back from the selected step, so the direct input leads and
 *  the trigger closes the list; a diamond contributes each ancestor once, and
 *  a cycle terminates because a step is never visited twice.
 */

export interface EdgeLike {
  source: string;
  target: string;
}

/** Ancestor ids of `selectedId`, nearest first. */
export function upstreamIds(selectedId: string, edges: readonly EdgeLike[]): string[] {
  const inbound = new Map<string, string[]>();
  for (const edge of edges) {
    const into = inbound.get(edge.target);
    if (into) into.push(edge.source);
    else inbound.set(edge.target, [edge.source]);
  }
  const seen = new Set([selectedId]);
  const ordered: string[] = [];
  const queue = [...(inbound.get(selectedId) ?? [])];
  for (let head = 0; head < queue.length; head += 1) {
    const id = queue[head];
    if (seen.has(id)) continue;
    seen.add(id);
    ordered.push(id);
    queue.push(...(inbound.get(id) ?? []));
  }
  return ordered;
}
