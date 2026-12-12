/**
 * Knowledge indexing 5.7: the knowledge-chat path in a workflow.
 *
 * Two small editor rules that make "search, then answer" the shape a workflow
 * takes without the author having to know about output shapes:
 *
 * - **A search that feeds a model hands it one item.** A search step's default
 *   output fans out, one item per passage, which is right for a step that acts
 *   on each passage and wrong for a model: it would answer once per passage.
 *   So when a search step is connected to a model step while its output shape
 *   is still the default, it switches to the single-item shape. A shape the
 *   author chose is never touched, and nothing changes after the connection.
 * - **Low-level steps leave the add-step dialog.** `tamtree.retrieve` and
 *   `tamtree.embed` are building blocks the knowledge search step and the
 *   knowledge base itself already cover. Flows that use them keep working
 *   (both still execute); they are just not offered for new work.
 */

import type { NodeInstance, NodeManifest } from './types';

/** Steps the add-step dialog no longer offers. They still run where used. */
export const HIDDEN_FROM_PALETTE: ReadonlySet<string> = new Set(['tamtree.retrieve', 'tamtree.embed']);

/** Steps that send their input to a model. */
export const MODEL_STEP_TYPES: ReadonlySet<string> = new Set([
  'tamtree.agent',
  'tamtree.agent_step',
  'tamtree.llm_chat',
  'tamtree.classify',
  'tamtree.extract',
]);

/** Each search step's output param: the fan-out default, and the one-item shape. */
const SEARCH_OUTPUT: Record<string, { fanOut: string; single: string }> = {
  'tamtree.knowledge_search': { fanOut: 'items', single: 'single' },
  'tamtree.retrieve': { fanOut: 'one_item_per_chunk', single: 'chunks_on_item' },
};

export function isModelStep(manifest: Pick<NodeManifest, 'name' | 'kind'> | undefined | null): boolean {
  return Boolean(manifest && (MODEL_STEP_TYPES.has(manifest.name) || manifest.kind === 'ai_root'));
}

/**
 * The search step's params once it is connected to `target`: the single-item
 * shape when `target` is a model step and the search's output is still the
 * fan-out default (or unset). `null` when nothing should change.
 */
export function searchParamsFeedingModel(
  search: Pick<NodeInstance, 'type' | 'params'>,
  target: Pick<NodeManifest, 'name' | 'kind'> | undefined | null,
): Record<string, unknown> | null {
  const shape = SEARCH_OUTPUT[search.type];
  if (!shape || !isModelStep(target)) return null;
  const current = search.params?.output;
  if (current !== undefined && current !== shape.fanOut) return null;
  return { ...search.params, output: shape.single };
}
