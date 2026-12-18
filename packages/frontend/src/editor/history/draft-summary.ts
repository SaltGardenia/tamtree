/**
 * Draft history wording.
 *
 * Two jobs, both pure so they are testable without a canvas:
 *
 * - `draftSummaryLine` turns a revision's server `summary` (see
 *   `draft_history.summarize`) into the one line the Draft history list shows
 *   under its time: "Removed 2 settings from seed", "Deleted step fetch".
 * - `removalNotice` is the same "did this edit remove something" rule the
 *   server checkpoints on, asked of two canvas drafts, for the undo toast
 *   that follows a removal. It counts what the author would count — the
 *   rows of a field list, not the one `fields` param that holds them.
 */

import type { DraftRevision, DraftSource, DraftSummary } from '../../lib/api/flows';
import { equalValue } from './diff';
import type { FlowDefinition, NodeInstance } from '../types';

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

export const SOURCE_LABEL: Record<DraftSource, string> = {
  editor: 'Edited',
  restore: 'Restored',
  rollback: 'Rolled back',
  proposal: 'Suggestion applied',
  push: 'Pushed from code',
  import: 'Imported',
  baseline: 'Earliest saved draft',
  api: 'Saved over the API',
};

function steps(ids: readonly string[]): string {
  return ids.length === 1 ? `step ${ids[0]}` : plural(ids.length, 'step');
}

/** The list's one-line description of what a revision changed. */
export function draftSummaryLine(source: DraftSource, summary: DraftSummary): string {
  if (source === 'baseline' || summary.initial) {
    return summary.nodes != null ? `${plural(summary.nodes, 'step')}` : 'The draft as it was';
  }
  const parts: string[] = [];
  if (summary.nodes_removed?.length) parts.push(`Deleted ${steps(summary.nodes_removed)}`);
  const removed = Object.entries(summary.params_removed ?? {});
  if (removed.length === 1) {
    const [node, count] = removed[0]!;
    parts.push(`Cleared ${plural(count, 'setting')} on ${node}`);
  } else if (removed.length > 1) {
    parts.push(`Cleared settings on ${plural(removed.length, 'step')}`);
  }
  if (summary.nodes_added?.length) parts.push(`Added ${steps(summary.nodes_added)}`);
  const changed = (summary.nodes_changed ?? []).filter(
    (id) => !(summary.params_removed && id in summary.params_removed),
  );
  if (changed.length) {
    parts.push(`Changed ${changed.length === 1 ? changed[0] : plural(changed.length, 'step')}`);
  }
  if (!parts.length && summary.connections_removed) {
    parts.push(`Removed ${plural(summary.connections_removed, 'connection')}`);
  }
  if (!parts.length && summary.connections_added) {
    parts.push(`Added ${plural(summary.connections_added, 'connection')}`);
  }
  if (!parts.length) return 'Moved steps around';
  const line = parts.join(' · ');
  return line.charAt(0).toUpperCase() + line.slice(1);
}

/** Whether a revision touched one step (for the step panel's Settings history). */
export function revisionTouchesStep(revision: DraftRevision, nodeId: string): boolean {
  const { summary } = revision;
  if (revision.source === 'baseline' || summary.initial) return true;
  return Boolean(
    summary.nodes_changed?.includes(nodeId) ||
      summary.nodes_added?.includes(nodeId) ||
      summary.nodes_removed?.includes(nodeId) ||
      (summary.params_removed && nodeId in summary.params_removed),
  );
}

const isEmpty = (value: unknown) =>
  value == null ||
  value === '' ||
  (Array.isArray(value) && value.length === 0) ||
  (typeof value === 'object' && !Array.isArray(value) && Object.keys(value as object).length === 0);

/** How many things `after` dropped from `before`: a key, a list row, or a
 *  non-empty value emptied. A changed non-empty value is an edit, not a
 *  removal. Mirrors `draft_history._value_removes`, counting instead of
 *  answering yes/no. */
export function removedCount(before: unknown, after: unknown): number {
  if (isEmpty(before)) return 0;
  if (isEmpty(after)) {
    if (Array.isArray(before)) return before.length;
    if (typeof before === 'object') return Object.keys(before as object).length;
    return 1;
  }
  if (Array.isArray(before) && Array.isArray(after)) {
    const shrunk = Math.max(0, before.length - after.length);
    return shrunk || before.reduce<number>((n, item, i) => n + removedCount(item, after[i]), 0);
  }
  if (typeof before === 'object' && typeof after === 'object' && !Array.isArray(before)) {
    const a = after as Record<string, unknown>;
    return Object.entries(before as Record<string, unknown>).reduce(
      (n, [key, value]) => n + (key in a ? removedCount(value, a[key]) : 1),
      0,
    );
  }
  return 0;
}

/** What a removal toast says, or null when the edit removed nothing worth
 *  offering an undo for. Connections alone do not count: a reconnect drag
 *  removes one on the way, and toasting every rewire would be noise. */
export function removalNotice(
  before: FlowDefinition | undefined,
  after: FlowDefinition | undefined,
): string | null {
  if (!before || !after || before === after) return null;
  const afterNodes = new Map(after.nodes.map((node) => [node.id, node]));
  const deleted = before.nodes.filter((node) => !afterNodes.has(node.id)).map((node) => node.id);
  if (deleted.length) return `Deleted ${steps(deleted)}`;
  const cleared: [string, number][] = [];
  for (const node of before.nodes) {
    const next = afterNodes.get(node.id) as NodeInstance;
    if (equalValue(node.params, next.params)) continue;
    const count = removedCount(node.params ?? {}, next.params ?? {});
    if (count) cleared.push([node.id, count]);
  }
  if (cleared.length === 1) {
    const [node, count] = cleared[0]!;
    return `Removed ${plural(count, 'field')} from ${node}`;
  }
  if (cleared.length > 1) return `Removed fields from ${plural(cleared.length, 'step')}`;
  return null;
}
