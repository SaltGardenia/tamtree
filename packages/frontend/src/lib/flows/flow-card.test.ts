import { describe, expect, it } from 'vitest';

import { flowAttentionTone, flowChips, flowStatus, flowStatusKey, flowTypeLabel } from './flow-card';
import type { FlowRollupEntry, StudioFlowSummary } from '../api/flows';

function makeFlow(overrides: Partial<StudioFlowSummary> = {}): StudioFlowSummary {
  return {
    id: 'f1',
    name: 'Support triage',
    flow_type: 'pipeline',
    step_count: 0,
    published_version: 0,
    is_active: false,
    publish_status: 'idle',
    has_subworkflow_trigger: false,
    sub_workflow_ids: [],
    folder_id: null,
    description: null,
    tags: [],
    managed_by: null,
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
    ...overrides,
  };
}

function makeEntry(overrides: Partial<FlowRollupEntry> = {}): FlowRollupEntry {
  return {
    flow_id: 'f1',
    runs: 0,
    runs_by_day: [0, 0, 0, 0, 0, 0, 0],
    last_run_at: null,
    spend_usd: 0,
    failed_runs: 0,
    ...overrides,
  };
}

describe('flowAttentionTone', () => {
  it('is neutral for a draft or published flow', () => {
    expect(flowAttentionTone(makeFlow())).toBe('neutral');
    expect(flowAttentionTone(makeFlow({ publish_status: 'pending_gate' }))).toBe('neutral');
    expect(flowAttentionTone(makeFlow({ publish_status: 'idle', published_version: 3 }))).toBe(
      'neutral',
    );
  });

  it('is warning only when the last publish attempt is blocked', () => {
    expect(flowAttentionTone(makeFlow({ publish_status: 'blocked' }))).toBe('warn');
  });
});

describe('flowStatusKey', () => {
  it('buckets a flow the same way the badge does, minus the display copy', () => {
    expect(flowStatusKey(makeFlow())).toBe('draft');
    expect(flowStatusKey(makeFlow({ published_version: 2 }))).toBe('published');
    expect(flowStatusKey(makeFlow({ publish_status: 'pending_gate' }))).toBe('pending_gate');
    expect(flowStatusKey(makeFlow({ published_version: 2, publish_status: 'blocked' }))).toBe(
      'blocked',
    );
  });

  it('lets the gate outrank a published version, as the badge does', () => {
    expect(flowStatusKey(makeFlow({ published_version: 3, publish_status: 'pending_gate' }))).toBe(
      'pending_gate',
    );
  });
});

describe('flowStatus', () => {
  it('reads Draft for a never-published flow', () => {
    expect(flowStatus(makeFlow())).toEqual({ label: 'Draft', tone: 'neutral' });
  });

  it('reads Published for a published, idle flow', () => {
    expect(flowStatus(makeFlow({ published_version: 2, publish_status: 'idle' }))).toEqual({
      label: 'Published',
      tone: 'good',
    });
  });

  it('reads Pending gate while a publish is running its gate', () => {
    expect(
      flowStatus(makeFlow({ published_version: 1, publish_status: 'pending_gate' })),
    ).toEqual({ label: 'Pending gate', tone: 'warn' });
  });

  it('reads Blocked when the last publish attempt failed its gate — outranks published_version', () => {
    expect(flowStatus(makeFlow({ published_version: 2, publish_status: 'blocked' }))).toEqual({
      label: 'Blocked',
      tone: 'danger',
    });
  });
});

describe('flowChips', () => {
  it('is empty for a flow with nothing attached and no rollup entry', () => {
    expect(flowChips(makeFlow())).toEqual([]);
  });

  it('omits zero counts — no folder chip when unfiled, no tag chip when untagged', () => {
    expect(flowChips(makeFlow({ folder_id: null, tags: [] }))).toEqual([]);
  });

  it('pluralises the tag count', () => {
    expect(flowChips(makeFlow({ tags: [{ id: 't1', name: 'production' }] }))).toEqual([
      { count: 1, label: 'tag' },
    ]);
    expect(
      flowChips(
        makeFlow({
          tags: [
            { id: 't1', name: 'production' },
            { id: 't2', name: 'billing' },
          ],
        }),
      ),
    ).toEqual([{ count: 2, label: 'tags' }]);
  });

  it('adds a folder chip when filed', () => {
    expect(flowChips(makeFlow({ folder_id: 'folder-1' }))).toEqual([{ count: 1, label: 'folder' }]);
  });

  it('adds a warning-toned failed-run chip only when the rollup entry has failures', () => {
    expect(flowChips(makeFlow(), makeEntry({ failed_runs: 0 }))).toEqual([]);
    expect(flowChips(makeFlow(), makeEntry({ failed_runs: 1 }))).toEqual([
      { count: 1, label: 'failed run', tone: 'warn' },
    ]);
    expect(flowChips(makeFlow(), makeEntry({ failed_runs: 3 }))).toEqual([
      { count: 3, label: 'failed runs', tone: 'warn' },
    ]);
  });

  it('combines every applicable chip in order', () => {
    expect(
      flowChips(
        makeFlow({ folder_id: 'folder-1', tags: [{ id: 't1', name: 'production' }] }),
        makeEntry({ failed_runs: 2 }),
      ),
    ).toEqual([
      { count: 1, label: 'tag' },
      { count: 1, label: 'folder' },
      { count: 2, label: 'failed runs', tone: 'warn' },
    ]);
  });
});

describe('flowTypeLabel', () => {
  it('labels a pipeline as Step-by-step and a crew as AI crew', () => {
    expect(flowTypeLabel(makeFlow({ flow_type: 'pipeline' }))).toBe('Step-by-step');
    expect(flowTypeLabel(makeFlow({ flow_type: 'crew' }))).toBe('AI crew');
  });
});
