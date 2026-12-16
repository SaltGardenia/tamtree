import { describe, expect, it } from 'vitest';

import { liveStatus, showRunChip, toolbarLayout, type ToolbarState } from './toolbar-layout';

/** One row of the design guide's per-mode table each. */
const pipeline: ToolbarState = {
  flowType: 'pipeline',
  publishedVersion: 3,
  isActive: true,
  changeCount: 0,
  hasTriggers: true,
};

describe('toolbarLayout', () => {
  it('draft, never published: Not published yet, Publish…, Plan run, Tests in ⋯', () => {
    const layout = toolbarLayout('draft', { ...pipeline, publishedVersion: 0, isActive: false, changeCount: null });
    expect(layout).toEqual({
      saveReceipt: true,
      status: { kind: 'live', status: 'unpublished' },
      secondary: 'publish',
      primary: 'plan-run',
      overflow: true,
      overflowAdds: ['tests'],
    });
  });

  it('draft, live, no changes: no Publish', () => {
    const layout = toolbarLayout('draft', pipeline);
    expect(layout.status).toEqual({ kind: 'live', status: 'active' });
    expect(layout.secondary).toBeNull();
    expect(layout.primary).toBe('plan-run');
    expect(layout.overflowAdds).toEqual(['tests']);
  });

  it('draft, live, N changes: Publish as the secondary', () => {
    expect(toolbarLayout('draft', { ...pipeline, changeCount: 4 }).secondary).toBe('publish');
  });

  it('draft, change count still loading: Publish stays offered', () => {
    expect(toolbarLayout('draft', { ...pipeline, changeCount: null }).secondary).toBe('publish');
  });

  it('draft, inactive with triggers: the amber chip', () => {
    const layout = toolbarLayout('draft', { ...pipeline, isActive: false, changeCount: 2 });
    expect(layout.status).toEqual({ kind: 'live', status: 'inactive-triggers' });
    expect(layout.secondary).toBe('publish');
  });

  it('draft, nothing that fires by itself: the grey chip with no on/off state', () => {
    const layout = toolbarLayout('draft', { ...pipeline, isActive: false, hasTriggers: false });
    expect(layout.status).toEqual({ kind: 'live', status: 'manual' });
    expect(layout.secondary).toBeNull();
  });

  it('case: the case chip, Run all tests, Plan run; Publish moves into ⋯', () => {
    expect(toolbarLayout('case', { ...pipeline, changeCount: 2 })).toEqual({
      saveReceipt: true,
      status: { kind: 'case' },
      secondary: 'run-all-tests',
      primary: 'plan-run',
      overflow: true,
      overflowAdds: ['publish', 'version-history', 'manage-tests'],
    });
  });

  it('run-data: Save as test case, Plan re-run, Publish in ⋯', () => {
    expect(toolbarLayout('run-data', { ...pipeline, canSaveRunAsCase: true })).toEqual({
      saveReceipt: true,
      status: { kind: 'run-data' },
      secondary: 'save-as-case',
      primary: 'plan-rerun',
      overflow: true,
      overflowAdds: ['publish'],
    });
    expect(toolbarLayout('run-data', pipeline).secondary).toBeNull();
  });

  it('run-view: read-only — no receipt, Edit with this data, no ⋯', () => {
    expect(toolbarLayout('run-view', { ...pipeline, canSaveRunAsCase: true })).toEqual({
      saveReceipt: false,
      status: { kind: 'run-view' },
      secondary: 'save-as-case',
      primary: 'edit-with-data',
      overflow: false,
      overflowAdds: [],
    });
  });

  it('run-view on a crew: no Edit with this data — the view is its one face', () => {
    expect(toolbarLayout('run-view', { ...pipeline, flowType: 'crew' }).primary).toBeNull();
  });

  it('version-view: read-only — Run tests on vN, Restore to draft…, no ⋯', () => {
    expect(
      toolbarLayout('version-view', { ...pipeline, canRunVersionTests: true, canRestoreVersion: true }),
    ).toEqual({
      saveReceipt: false,
      status: { kind: 'version-view' },
      secondary: 'run-tests-on-version',
      primary: 'restore-to-draft',
      overflow: false,
      overflowAdds: [],
    });
    // Without write access or tests, neither action is offered.
    const bare = toolbarLayout('version-view', pipeline);
    expect([bare.secondary, bare.primary]).toEqual([null, null]);
  });

  it('crew draft: the live chip, Publish when changed, Try your crew, no Tests', () => {
    const layout = toolbarLayout('draft', { ...pipeline, flowType: 'crew', changeCount: 1 });
    expect(layout.status).toEqual({ kind: 'live', status: 'active' });
    expect(layout.secondary).toBe('publish');
    expect(layout.primary).toBe('try-crew');
    expect(layout.overflowAdds).toEqual([]);
    expect(toolbarLayout('draft', { ...pipeline, flowType: 'crew' }).secondary).toBeNull();
  });
});

describe('liveStatus', () => {
  it('is unpublished before the first publish, whatever the flag says', () => {
    expect(liveStatus(0, true, true)).toBe('unpublished');
  });

  it('warns only when an inactive live version has something to fire', () => {
    expect(liveStatus(2, true, true)).toBe('active');
    expect(liveStatus(2, false, true)).toBe('inactive-triggers');
  });

  it('names no on/off state when nothing fires by itself, whatever the flag says', () => {
    expect(liveStatus(2, true, false)).toBe('manual');
    expect(liveStatus(2, false, false)).toBe('manual');
  });

  it('stays quiet when the draft has removed every trigger the live version has', () => {
    expect(liveStatus(2, false, true, false)).toBe('inactive');
    expect(liveStatus(2, true, true, false)).toBe('active');
  });

  it('stays quiet, not manual, while the live version loads', () => {
    expect(liveStatus(2, true, null)).toBe('active');
    expect(liveStatus(2, false, null)).toBe('inactive');
  });
});

describe('showRunChip', () => {
  const settled = { inFlight: false, triggerError: false };

  it('leaves a settled run to the mode chip on a run’s data or a run as it ran', () => {
    expect(showRunChip('run-view', settled)).toBe(false);
    expect(showRunChip('run-data', settled)).toBe(false);
  });

  it('shows a run in flight or a failed start in those modes', () => {
    expect(showRunChip('run-data', { inFlight: true, triggerError: false })).toBe(true);
    expect(showRunChip('run-view', { inFlight: false, triggerError: true })).toBe(true);
  });

  it('is unchanged in the other modes', () => {
    expect(showRunChip('draft', settled)).toBe(true);
    expect(showRunChip('case', settled)).toBe(true);
  });
});
