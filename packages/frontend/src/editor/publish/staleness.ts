/**
 * What changed since the run on screen.
 *
 * A step whose configuration differs from the definition the open run
 * executed is **changed since this run**: its recorded output is not what it
 * would produce now. Every step downstream of a changed step has a **stale
 * input**. Both are derived here, in the client, from the run's own definition
 * snapshot — never parsed out of a run status (`types.ts` `stale`).
 */
import { diffValues } from '../steppanel/attempt-diff';
import type { FlowDefinition, NodeInstance } from '../types';

/** The parts of a step that change what it does. Position and notes do not.
 *  Key order is not behaviour: the run's snapshot comes back from a JSONB
 *  column, which re-sorts every object's keys, so a plain `JSON.stringify`
 *  flagged untouched steps as changed. Empty, null and absent are one value
 *  for the same reason (`settings: {}` against no `settings`). */
function behaviour(node: NodeInstance): string {
  return JSON.stringify(
    canonical({
      type: node.type,
      params: node.params,
      settings: node.settings,
      credentials: node.credentials,
    }),
  );
}

function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical);
  if (value === null || typeof value !== 'object') return value;
  const out: Record<string, unknown> = {};
  for (const key of Object.keys(value as Record<string, unknown>).sort()) {
    const inner = canonical((value as Record<string, unknown>)[key]);
    if (inner === undefined || inner === null) continue;
    if (typeof inner === 'object' && !Array.isArray(inner) && Object.keys(inner).length === 0) continue;
    out[key] = inner;
  }
  return out;
}

export function changedSince(ran: FlowDefinition, draft: FlowDefinition): Set<string> {
  const before = new Map(ran.nodes.map((node) => [node.id, behaviour(node)]));
  const changed = new Set<string>();
  for (const node of draft.nodes) {
    const was = before.get(node.id);
    if (was === undefined || was !== behaviour(node)) changed.add(node.id);
  }
  return changed;
}

/** Steps fed, directly or not, by a changed step (excluding the changed ones). */
export function staleDownstream(
  changed: ReadonlySet<string>,
  connections: ReadonlyArray<{ from_node: string; to_node: string }>,
): Set<string> {
  const stale = new Set<string>();
  const frontier = [...changed];
  while (frontier.length > 0) {
    const current = frontier.pop()!;
    for (const edge of connections) {
      if (edge.from_node === current && !changed.has(edge.to_node) && !stale.has(edge.to_node)) {
        stale.add(edge.to_node);
        frontier.push(edge.to_node);
      }
    }
  }
  return stale;
}

/** One changed field of a step since the run, as the Output
 *  pane names it ("quality final → draft"). */
export interface FieldChange {
  /** Under the step: `params.quality`, `settings.retries`, `credentials.aws`. */
  path: string;
  before?: unknown;
  after?: unknown;
}

/** What changed in one step since the run, field by field, on
 *  the same canonical form `changedSince` compares — so the two never
 *  disagree about whether a step changed. */
export function changedFields(ran: NodeInstance | undefined, draft: NodeInstance): FieldChange[] {
  const parts = (node: NodeInstance | undefined) =>
    (canonical({
      type: node?.type,
      params: node?.params,
      settings: node?.settings,
      credentials: node?.credentials,
    }) ?? {}) as Record<string, unknown>;
  return diffValues(parts(ran), parts(draft)).map(({ path, before, after }) => ({ path, before, after }));
}

/** The changed steps that feed `nodeId`, nearest first: the
 *  walk stops at a changed step, since that is what made the rest stale. */
export function changedFeeding(
  nodeId: string,
  changed: ReadonlySet<string>,
  connections: ReadonlyArray<{ from_node: string; to_node: string }>,
): string[] {
  const found: string[] = [];
  const seen = new Set<string>([nodeId]);
  const frontier = [nodeId];
  while (frontier.length > 0) {
    const current = frontier.shift()!;
    for (const edge of connections) {
      if (edge.to_node !== current || seen.has(edge.from_node)) continue;
      seen.add(edge.from_node);
      if (changed.has(edge.from_node)) found.push(edge.from_node);
      else frontier.push(edge.from_node);
    }
  }
  return found;
}

/** Why a step's recorded output is out of date, for the
 *  Output pane: its own changed fields, and the changed steps feeding it. */
export interface RunChange {
  runId: string;
  fields: FieldChange[];
  /** The run's params, when only params changed: "Revert to run's settings". */
  ranParams?: Record<string, unknown>;
  feeding: Array<{ id: string; fields: string[] }>;
}

const fieldName = (path: string) => path.replace(/^(params|settings|credentials)\./, '');

export function runChangeFor(
  nodeId: string,
  runId: string,
  ran: FlowDefinition,
  draftNodes: ReadonlyArray<NodeInstance>,
  changed: ReadonlySet<string>,
  connections: ReadonlyArray<{ from_node: string; to_node: string }>,
): RunChange | null {
  const ranById = new Map(ran.nodes.map((node) => [node.id, node]));
  const draftById = new Map(draftNodes.map((node) => [node.id, node]));
  const own = changed.has(nodeId) && draftById.has(nodeId)
    ? changedFields(ranById.get(nodeId), draftById.get(nodeId)!)
    : [];
  const feeding = changedFeeding(nodeId, changed, connections).map((id) => ({
    id,
    fields: draftById.has(id) ? changedFields(ranById.get(id), draftById.get(id)!).map((f) => fieldName(f.path)) : [],
  }));
  if (own.length === 0 && feeding.length === 0) return null;
  const ranNode = ranById.get(nodeId);
  const paramsOnly = own.length > 0 && own.every((f) => f.path.startsWith('params.'));
  return {
    runId,
    fields: own,
    ranParams: paramsOnly && ranNode ? { ...(ranNode.params ?? {}) } : undefined,
    feeding,
  };
}
