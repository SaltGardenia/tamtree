/**
 * subflow-nodes — which steps run another flow, and what each one says about
 * the child it runs (workflow-v3 phase 2).
 *
 * Pure and UI-free: a node type and a resolved child summary in, a
 * phrase out. The canvas card and the expand-in-place group header both read
 * from here, so "Enrich leads · 7 steps" cannot come to mean one thing in one
 * place and another in the other.
 *
 * The membership list is `CHILD_FLOW_TYPES`, owned by `extract-loop.ts` — the
 * same set that refuses to extract a child-flow step into a loop. One list, so
 * a fourth child-flow node type cannot become visible to the canvas card while
 * staying invisible to the extraction rule.
 *
 * The id lives under a different param name for Crew (`crew_flow_id`) than for
 * Loop and Sub-workflow (`flow_id`), which is why membership alone is not
 * enough and the table below maps type → param.
 */

import { CHILD_FLOW_TYPES } from './extract-loop';

/** Where each child-flow step keeps the id of the flow it runs. Crew is the
 *  odd one out: its reference is `crew_flow_id`, because a crew node also
 *  carries `flow_id`-shaped params for other purposes and the two must not
 *  collide. */
const CHILD_FLOW_ID_PARAM: Record<string, string> = {
  'tamtree.loop': 'flow_id',
  'tamtree.subworkflow': 'flow_id',
  'tamtree.crew': 'crew_flow_id',
};

/** What the card needs to know about the child, resolved from the `['flows']`
 *  listing. `steps` counts the child's *draft* nodes — the listing ships the
 *  draft definition, and the draft is what drilling in will show. */
export interface SubflowSummary {
  readonly name: string;
  readonly steps: number;
}

/** A resolved subtitle and the tone it reads in. `missing` is the dangling
 *  case — a reference to a flow that is no longer listed. */
export interface SubflowSubtitle {
  readonly text: string;
  readonly tone: 'normal' | 'danger';
}

export function isChildFlowStep(nodeType: string): boolean {
  return CHILD_FLOW_TYPES.has(nodeType);
}

/** The id of the flow a child-flow step runs, or `null` when the step is not
 *  one, or has nothing chosen yet. Tolerates a non-string param — the value
 *  reaches here straight from stored JSON. */
export function childFlowId(
  nodeType: string,
  params: Readonly<Record<string, unknown>>,
): string | null {
  const key = CHILD_FLOW_ID_PARAM[nodeType];
  if (!key) return null;
  const raw = params[key];
  const id = typeof raw === 'string' ? raw.trim() : '';
  return id || null;
}

/**
 * The card's second line for a child-flow step, or `null` to leave whatever
 * was there (the category).
 *
 * `null` rather than a placeholder in both *unresolved* cases — no flow chosen
 * yet, and a listing that has not loaded — for the reason `knowledge-nodes.ts`
 * gives at length: a canvas is read at a glance and mostly while something
 * else is being done, so a line that flickers through "no flow" on every open
 * costs more than the category it replaced. Pass `flows: null` while the query
 * is in flight; that is what separates "not loaded yet" from "not there".
 *
 * A *dangling* id is the one case that does speak up, in danger tone. It is
 * not a loading state that will resolve itself — the flow this step runs is
 * gone, the step will fail when it runs, and the canvas is where somebody will
 * notice before it does.
 */
export function subflowSubtitle(
  nodeType: string,
  params: Readonly<Record<string, unknown>>,
  flows: ReadonlyMap<string, SubflowSummary> | null,
): SubflowSubtitle | null {
  const id = childFlowId(nodeType, params);
  if (!id) return null;
  if (!flows) return null;
  const child = flows.get(id);
  if (!child) return { text: 'missing flow', tone: 'danger' };
  const steps = `${child.steps} ${child.steps === 1 ? 'step' : 'steps'}`;
  return { text: `${child.name} · ${steps}`, tone: 'normal' };
}
