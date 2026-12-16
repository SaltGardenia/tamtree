/**
 * The derived card facts — the zero-suppression, the pluralisation, and the one
 * state that is a finding rather than a choice.
 */

import { describe, expect, it } from 'vitest';

import {
  collectionChips,
  collectionDefaultName,
  collectionFooter,
  collectionMatchesSearch,
  collectionTone,
} from './collection-card';
import type { ModelCollection } from '../api/model-collections';

const member = (name: string, position: number, modality = 'chat') => ({
  profile_id: `p-${name}`,
  name,
  provider: 'openai',
  model: 'gpt-4o-mini',
  modality,
  position,
});

const collection = (overrides: Partial<ModelCollection> = {}): ModelCollection => ({
  id: 'c1',
  slug: 'fast',
  name: 'Fast',
  description: 'Cheapest and quickest.',
  builtin: null,
  modality: 'chat',
  members: [member('cheap', 0)],
  used_by_agents: 0,
  created_at: '2026-08-19T10:00:00',
  updated_at: '2026-08-19T10:00:00',
  ...overrides,
});

describe('collectionTone', () => {
  it('flags an empty collection — it is selectable nowhere and falls back silently', () => {
    expect(collectionTone(collection({ members: [] }))).toBe('warn');
  });

  it('leaves a single-model collection alone — no spare is a choice, not a defect', () => {
    expect(collectionTone(collection())).toBeUndefined();
  });
});

describe('collectionChips', () => {
  it('says "no models" in words rather than rendering a zero', () => {
    expect(collectionChips(collection({ members: [] }))).toEqual([
      { label: 'no models yet', count: '!', tone: 'warn' },
    ]);
  });

  it('pluralises at the call site and omits the counts that are zero', () => {
    expect(collectionChips(collection())).toEqual([{ label: 'model', count: 1 }]);
    expect(collectionChips(collection({ members: [member('a', 0), member('b', 1)] }))).toEqual([
      { label: 'models', count: 2 },
      { label: 'backup', count: 1 },
    ]);
  });

  it('never counts backups on a collection that cannot fail over', () => {
    const embedding = collection({
      modality: 'embedding',
      members: [member('e1', 0, 'embedding'), member('e2', 1, 'embedding')],
    });
    expect(collectionChips(embedding)).toEqual([{ label: 'models', count: 2 }]);
  });

  it('counts the agents using it, once there are any', () => {
    expect(collectionChips(collection({ used_by_agents: 1 }))).toContainEqual({
      label: 'agent',
      count: 1,
    });
  });
});

describe('collectionFooter', () => {
  it('says what an empty collection actually does', () => {
    expect(collectionFooter(collection({ members: [] }))).toBe(
      'Falls back to the workspace default',
    );
    expect(collectionDefaultName(collection({ members: [] }))).toBeNull();
  });

  it('names the head, and says when there is no failover behind it', () => {
    expect(collectionFooter(collection())).toBe('Starts with cheap');
    expect(
      collectionFooter(
        collection({ modality: 'embedding', members: [member('e1', 0, 'embedding')] }),
      ),
    ).toBe('Uses e1 — embeddings never fails over');
  });
});

describe('collectionMatchesSearch', () => {
  it('matches the name, the identifier, the description and the models inside', () => {
    const fast = collection();
    for (const needle of ['fas', 'FAST', 'quickest', 'cheap']) {
      expect(collectionMatchesSearch(fast, needle)).toBe(true);
    }
    expect(collectionMatchesSearch(fast, 'claude')).toBe(false);
  });

  it('treats a blank search as no filter at all', () => {
    expect(collectionMatchesSearch(collection(), '   ')).toBe(true);
  });
});
