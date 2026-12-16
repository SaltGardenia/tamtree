import { describe, expect, it } from 'vitest';

import { stepChanges } from './StepSettingsHistory';
import { DEFAULT_NODE_SETTINGS, type NodeInstance } from '../types';

const node = (params: Record<string, unknown>, overrides: Partial<NodeInstance> = {}): NodeInstance => ({
  id: 'seed',
  type: 'tamtree.set',
  type_version: 1,
  params,
  position: [0, 0],
  settings: DEFAULT_NODE_SETTINGS,
  credentials: {},
  ...overrides,
});

describe('stepChanges', () => {
  it('lists each param that differs, then and now', () => {
    expect(stepChanges(node({ fields: { a: '1' }, mode: 'x' }), node({ mode: 'x' }))).toEqual([
      { key: 'fields', then: { a: '1' }, now: undefined },
    ]);
  });

  it('covers step settings and the note, and ignores position', () => {
    const then = node({}, { note: 'why', position: [5, 5] });
    const now = node({}, { settings: { ...DEFAULT_NODE_SETTINGS, retry_on_fail: true } });
    expect(stepChanges(then, now).map((c) => c.key)).toEqual(['Step settings', 'Note']);
  });

  it('says everything differs from a step that is gone', () => {
    expect(stepChanges(node({ a: '1' }), null).map((c) => c.key)).toContain('a');
  });
});
