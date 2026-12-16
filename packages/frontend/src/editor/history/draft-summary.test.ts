import { describe, expect, it } from 'vitest';

import type { DraftRevision } from '../../lib/api/flows';
import { draftSummaryLine, removalNotice, removedCount, revisionTouchesStep } from './draft-summary';
import { DEFAULT_NODE_SETTINGS, type FlowDefinition, type NodeInstance } from '../types';

const node = (id: string, params: Record<string, unknown> = {}): NodeInstance => ({
  id,
  type: 'tamtree.set',
  type_version: 1,
  params,
  position: [0, 0],
  settings: DEFAULT_NODE_SETTINGS,
  credentials: {},
});

const def = (nodes: NodeInstance[]): FlowDefinition => ({
  api_version: 'tamtree.dev/v1',
  flow_type: 'pipeline',
  nodes,
  connections: [],
  nodes_in_order: nodes.map((n) => n.id),
});

const revision = (overrides: Partial<DraftRevision>): DraftRevision => ({
  id: 'r1',
  source: 'editor',
  author_id: null,
  author_name: null,
  summary: {},
  restored_from: null,
  created_at: '2026-10-23T10:00:00Z',
  updated_at: '2026-10-23T10:00:00Z',
  ...overrides,
});

describe('draftSummaryLine', () => {
  it('names what was removed first, in the author’s words', () => {
    expect(draftSummaryLine('editor', { nodes_removed: ['fetch'], connections_removed: 1 })).toBe(
      'Deleted step fetch',
    );
    expect(
      draftSummaryLine('editor', { nodes_changed: ['seed'], params_removed: { seed: 2 } }),
    ).toBe('Cleared 2 settings on seed');
  });

  it('reads additions and changes when nothing was removed', () => {
    expect(draftSummaryLine('editor', { nodes_added: ['a', 'b'], nodes_changed: ['c'] })).toBe(
      'Added 2 steps · Changed c',
    );
    expect(draftSummaryLine('editor', {})).toBe('Moved steps around');
  });

  it('describes the baseline by its size', () => {
    expect(draftSummaryLine('baseline', { initial: true, nodes: 3 })).toBe('3 steps');
  });
});

describe('revisionTouchesStep', () => {
  it('matches any mention of the step, and always the baseline', () => {
    expect(revisionTouchesStep(revision({ summary: { nodes_changed: ['seed'] } }), 'seed')).toBe(true);
    expect(revisionTouchesStep(revision({ summary: { params_removed: { seed: 1 } } }), 'seed')).toBe(true);
    expect(revisionTouchesStep(revision({ summary: { nodes_changed: ['other'] } }), 'seed')).toBe(false);
    expect(revisionTouchesStep(revision({ source: 'baseline' }), 'seed')).toBe(true);
  });
});

describe('removedCount', () => {
  it('counts rows and keys the way an author would', () => {
    expect(removedCount({ a: '1', b: '2', c: '3' }, { c: '3' })).toBe(2);
    expect(removedCount([1, 2, 3], [1])).toBe(2);
    expect(removedCount('hello', '')).toBe(1);
  });

  it('does not count an edit or an addition as a removal', () => {
    expect(removedCount({ a: '1' }, { a: '2' })).toBe(0);
    expect(removedCount({ a: '1' }, { a: '1', b: '2' })).toBe(0);
    expect(removedCount('', 'x')).toBe(0);
  });
});

describe('removalNotice', () => {
  it('says when a step was deleted', () => {
    expect(removalNotice(def([node('a'), node('b')]), def([node('a')]))).toBe('Deleted step b');
  });

  it('counts the fields cleared on one step', () => {
    const before = def([node('seed', { fields: { a: '1', b: '2', c: '3' } })]);
    const after = def([node('seed', { fields: { c: '3' } })]);
    expect(removalNotice(before, after)).toBe('Removed 2 fields from seed');
  });

  it('stays quiet for edits, additions and moves', () => {
    const before = def([node('seed', { fields: { a: '1' } })]);
    expect(removalNotice(before, def([node('seed', { fields: { a: '2' } })]))).toBeNull();
    expect(removalNotice(before, def([node('seed', { fields: { a: '1' } }), node('x')]))).toBeNull();
    expect(removalNotice(before, before)).toBeNull();
    expect(removalNotice(undefined, before)).toBeNull();
  });
});
