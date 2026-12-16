/**
 * Pure, tested derived values for the `/flows` listing card and table
 * (listing conformance PR3) — no JSX, so zero-suppression, pluralisation and
 * attention/status derivation are unit-testable without mounting anything.
 */

import type { FlowRollupEntry, StudioFlowSummary } from '../api/flows';

function plural(count: number, singular: string, pluralForm = `${singular}s`): string {
  return count === 1 ? singular : pluralForm;
}

/** `warning` iff something *true* needs attention: the last publish attempt
 *  failed its gate. A tone override outranks the identity tile's derived
 *  hue. */
export function flowAttentionTone(flow: StudioFlowSummary): 'neutral' | 'warn' {
  return flow.publish_status === 'blocked' ? 'warn' : 'neutral';
}

export type FlowStatusTone = 'neutral' | 'good' | 'warn' | 'danger';

export interface FlowStatus {
  label: string;
  tone: FlowStatusTone;
}

/** One `Badge` word for the card/table — never the `badge` slot, which the
 *  skill reserves for one `<Identifier>` (here `v{published_version}`). */
export function flowStatus(flow: StudioFlowSummary): FlowStatus {
  if (flow.publish_status === 'blocked') return { label: 'Blocked', tone: 'danger' };
  if (flow.publish_status === 'pending_gate') return { label: 'Pending gate', tone: 'warn' };
  if (flow.published_version > 0) return { label: 'Published', tone: 'good' };
  return { label: 'Draft', tone: 'neutral' };
}

export type FlowStatusKey = 'draft' | 'published' | 'pending_gate' | 'blocked';

/** The same four buckets `flowStatus` badges, as a stable key the `/flows`
 *  Status filter can hold in state — the label is display copy and would tie
 *  the filter's URL/state vocabulary to wording that is free to change. */
export function flowStatusKey(flow: StudioFlowSummary): FlowStatusKey {
  if (flow.publish_status === 'blocked') return 'blocked';
  if (flow.publish_status === 'pending_gate') return 'pending_gate';
  if (flow.published_version > 0) return 'published';
  return 'draft';
}

export interface FlowChip {
  count: number | string;
  label: string;
  tone?: 'warn';
}

/** Chips in display order, omitting any that would read as zero. Failed
 *  runs only appears when a rollup entry is passed — a flow without one
 *  (yet) simply gets the tag/folder chips. */
export function flowChips(flow: StudioFlowSummary, entry?: FlowRollupEntry): FlowChip[] {
  const chips: FlowChip[] = [];

  if (flow.tags.length > 0) {
    chips.push({ count: flow.tags.length, label: plural(flow.tags.length, 'tag') });
  }
  if (flow.folder_id) {
    chips.push({ count: 1, label: 'folder' });
  }
  if (entry && entry.failed_runs > 0) {
    chips.push({
      count: entry.failed_runs,
      label: plural(entry.failed_runs, 'failed run'),
      tone: 'warn',
    });
  }

  return chips;
}

/** The type label shown in the card footer and the table's Type column. */
export function flowTypeLabel(flow: StudioFlowSummary): string {
  return flow.flow_type === 'crew' ? 'AI crew' : 'Step-by-step';
}
