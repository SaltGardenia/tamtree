import { describe, expect, it } from 'vitest';

import type { FlowDefinition, NodeInstance } from '../../editor/types';
import type { FlowVersionDetail, RunDefinition, StudioRun } from '../../lib/api/flows';
import { canvasState, type CanvasStateInput } from './editor-canvas-state';

function node(id: string, params: Record<string, unknown> = {}): NodeInstance {
  return {
    id,
    type: 'set_fields',
    type_version: 1,
    params,
    position: [0, 0],
    settings: {} as NodeInstance['settings'],
    credentials: {},
  };
}

function definition(...nodes: NodeInstance[]): FlowDefinition {
  return {
    api_version: 'tamtree.dev/v1',
    flow_type: 'pipeline',
    nodes,
    connections: [],
    nodes_in_order: nodes.map((n) => n.id),
  };
}

const SERVER = definition(node('a'));

function input(overrides: Partial<CanvasStateInput> = {}): CanvasStateInput {
  return {
    flowType: 'pipeline',
    runMode: 'build',
    runId: null,
    viewing: false,
    viewingVersion: false,
    viewedVersionNumber: null,
    viewedVersion: undefined,
    runDataDefinition: undefined,
    viewedDefinition: undefined,
    pinnedRun: undefined,
    caseName: null,
    ownDraft: null,
    draftForCount: SERVER,
    editorDefinition: SERVER,
    ...overrides,
  };
}

describe('canvasState', () => {
  it('shows the draft, from what the server holds, when nothing else is pinned', () => {
    const state = canvasState(input());
    expect(state.canvasMode).toEqual({ kind: 'draft' });
    expect(state.canvasDefinition).toBe(SERVER);
    expect(state.runDiff).toBeNull();
  });

  it('starts a remounting canvas from this flow’s own draft over the server’s', () => {
    const draft = definition(node('a'), node('b'));
    const state = canvasState(input({ ownDraft: draft, draftForCount: draft }));
    expect(state.canvasDefinition).toEqual({ ...draft, flow_type: 'pipeline' });
  });

  it('names the test case in case mode', () => {
    expect(canvasState(input({ caseName: 'Refund' })).canvasMode).toEqual({ kind: 'case', caseName: 'Refund' });
  });

  it('counts the steps the draft changed since the run it is editing on', () => {
    const ran: RunDefinition = { source: 'version', flow_version: 3, definition: definition(node('a', { x: 1 })) };
    const state = canvasState(
      input({
        runMode: 'edit',
        runId: 'run-0000-abcdef',
        runDataDefinition: ran,
        pinnedRun: { flow_version: 3 } as StudioRun,
        draftForCount: definition(node('a', { x: 2 }), node('b')),
      }),
    );
    expect(state.runStepsDiffer).toBe(2);
    expect(state.runVersion).toBe(3);
    expect(state.canvasMode).toEqual({ kind: 'run-data', runLabel: 'Run #abcdef', version: 'v3', stepsDiffer: 2 });
  });

  it('shows a viewed version on its own definition, under this flow’s type', () => {
    const viewed = { definition: definition(node('v')), published_at: '2026-12-01', published_by_name: 'Ana' };
    const state = canvasState(
      input({
        flowType: 'crew',
        viewingVersion: true,
        viewedVersionNumber: 4,
        viewedVersion: viewed as unknown as FlowVersionDetail,
      }),
    );
    expect(state.canvasMode).toEqual({ kind: 'version-view', version: 4, publishedAt: '2026-12-01', publishedBy: 'Ana' });
    expect(state.canvasDefinition).toEqual({ ...viewed.definition, flow_type: 'crew' });
  });

  it('has no canvas while a viewed run’s definition is still loading', () => {
    const state = canvasState(input({ viewing: true, runMode: 'view', runId: 'run-1' }));
    expect(state.canvasDefinition).toBeNull();
    expect(state.canvasMode).toMatchObject({ kind: 'run-view', version: '' });
  });
});
