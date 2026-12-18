import { describe, expect, it } from 'vitest';

import { changedFeeding, changedFields, changedSince, runChangeFor, staleDownstream } from './staleness';
import type { FlowDefinition } from '../types';

const node = (id: string, params: Record<string, unknown> = {}, x = 0) => ({
  id,
  type: 't',
  type_version: 1,
  params,
  position: [x, 0] as [number, number],
  settings: { retry_on_fail: false, max_retries: 0, on_error: 'stop' as const, timeout_s: null },
  credentials: {},
});

describe('staleness (6.1)', () => {
  it('a step whose behaviour changed, or that is new, changed since the run', () => {
    const ran = { nodes: [node('a', { x: 1 }), node('b'), node('c')] } as unknown as FlowDefinition;
    const draft = {
      // `a` moved only (position is not behaviour); `b` changed; `d` is new.
      nodes: [node('a', { x: 1 }, 300), node('b', { y: 2 }), node('c'), node('d')],
    } as unknown as FlowDefinition;
    expect([...changedSince(ran, draft)].sort()).toEqual(['b', 'd']);
  });

  it('ignores key order and empty values, as a run snapshot read back from JSONB has them', () => {
    const ran = {
      nodes: [{ ...node('a', { b: 1, a: { y: 2, x: 1 } }), settings: undefined, credentials: undefined }],
    } as unknown as FlowDefinition;
    const draft = {
      nodes: [{ ...node('a', { a: { x: 1, y: 2 }, b: 1 }), settings: {}, credentials: {} }],
    } as unknown as FlowDefinition;
    expect([...changedSince(ran, draft)]).toEqual([]);
  });

  it('everything downstream of a changed step has a stale input', () => {
    const edges = [
      { from_node: 'a', to_node: 'b' },
      { from_node: 'b', to_node: 'c' },
      { from_node: 'c', to_node: 'd' },
      { from_node: 'x', to_node: 'd' },
    ];
    expect([...staleDownstream(new Set(['b']), edges)].sort()).toEqual(['c', 'd']);
  });
});

/* The Output pane names what changed, here and upstream. */
describe('what changed since the run', () => {
  const ran = {
    nodes: [node('settings', { quality: 'final', bucket: 'b' }), node('input'), node('render', { wait: 30 })],
  } as unknown as FlowDefinition;
  const draftNodes = [node('settings', { quality: 'draft', bucket: 'b' }), node('input'), node('render', { wait: 30 })];
  const wires = [
    { from_node: 'settings', to_node: 'input' },
    { from_node: 'input', to_node: 'render' },
  ];
  const changed = changedSince(ran, { nodes: draftNodes } as unknown as FlowDefinition);

  it('lists a step’s changed fields on the form changedSince compares', () => {
    expect(changedFields(ran.nodes[0], draftNodes[0])).toEqual([
      { path: 'params.quality', before: 'final', after: 'draft' },
    ]);
    // Key order and empties are not changes, as changedSince has it.
    expect(
      changedFields(node('x', { b: 1, a: { y: 2, x: 1 } }) as never, { ...node('x', { a: { x: 1, y: 2 }, b: 1 }), credentials: undefined } as never),
    ).toEqual([]);
  });

  it('finds the changed steps feeding a step, stopping at the first changed one', () => {
    expect(changedFeeding('render', changed, wires)).toEqual(['settings']);
    expect(changedFeeding('settings', changed, wires)).toEqual([]);
  });

  it('offers the run’s params back only when only params changed', () => {
    const own = runChangeFor('settings', 'run-1', ran, draftNodes, changed, wires);
    expect(own?.ranParams).toEqual({ quality: 'final', bucket: 'b' });
    const downstream = runChangeFor('render', 'run-1', ran, draftNodes, changed, wires);
    expect(downstream).toEqual({ runId: 'run-1', fields: [], ranParams: undefined, feeding: [{ id: 'settings', fields: ['quality'] }] });
    const settingsChanged = [{ ...draftNodes[0], settings: { ...draftNodes[0].settings, max_retries: 3 } }, ...draftNodes.slice(1)];
    expect(
      runChangeFor('settings', 'run-1', ran, settingsChanged, changed, wires)?.ranParams,
    ).toBeUndefined();
  });
});
