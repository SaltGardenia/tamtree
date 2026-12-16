import { describe, expect, it } from 'vitest';

import type { KnowledgeBase } from '../api/knowledge';
import {
  kbActivity,
  kbAttentionTone,
  kbCountChips,
  kbDraftSummary,
  kbEmbeddingLabel,
  kbHref,
  kbIsStale,
  kbMatchesSearch,
  kbSyncAgeMs,
} from './knowledge-card';

const kb = (overrides: Partial<KnowledgeBase> = {}) =>
  ({
    name: 'Handbook',
    description: 'HR docs',
    document_count: 0,
    chunk_count: 0,
    active_document_count: 0,
    error_document_count: 0,
    embed_model: '',
    embed_profile: '',
    last_synced_at: null,
    sync_frequency: 'manual',
    ...overrides,
  }) as KnowledgeBase;

describe('kbAttentionTone', () => {
  it('warns only for something true and actionable', () => {
    // "Empty" is not a problem — it is a base someone made a minute ago.
    expect(kbAttentionTone(kb())).toBe('neutral');
    expect(kbAttentionTone(kb({ document_count: 0 }))).toBe('neutral');
    expect(kbAttentionTone(kb({ error_document_count: 1 }))).toBe('warn');
  });
});

describe('kbCountChips', () => {
  it('omits zero counts rather than rendering them', () => {
    expect(kbCountChips(kb())).toEqual([]);
  });

  it('pluralises at the call site, singular included', () => {
    expect(kbCountChips(kb({ document_count: 1, chunk_count: 1 }))).toEqual([
      { count: 1, label: 'document' },
      { count: 1, label: 'passage' },
    ]);
    expect(kbCountChips(kb({ document_count: 2, chunk_count: 9 }))).toEqual([
      { count: 2, label: 'documents' },
      { count: 9, label: 'passages' },
    ]);
  });
});

describe('kbActivity', () => {
  it('is idle when nothing is happening', () => {
    expect(kbActivity(kb())).toEqual({ kind: 'idle' });
  });

  it('leads with activity when a base is both working and holding a failure', () => {
    // The failure is still there to read once it settles; what it is doing now
    // is the better description.
    expect(kbActivity(kb({ active_document_count: 2, error_document_count: 1 }))).toEqual({
      kind: 'working',
      label: 'Updating',
    });
  });

  it('reports failures once the work stops, pluralising honestly', () => {
    expect(kbActivity(kb({ error_document_count: 1 }))).toEqual({
      kind: 'failing',
      label: '1 needs attention',
    });
    expect(kbActivity(kb({ error_document_count: 4 }))).toEqual({
      kind: 'failing',
      label: '4 need attention',
    });
  });
});

describe('kbEmbeddingLabel', () => {
  it('prefers the recorded provenance over the configured profile', () => {
    // The `embed_model` is what the vectors were actually made with; the
    // profile is only what the next ingest intends to use.
    expect(kbEmbeddingLabel(kb({ embed_model: 'openai/text-3', embed_profile: 'other' }))).toBe(
      'openai/text-3',
    );
  });

  it('falls back to the profile, then to nothing at all', () => {
    expect(kbEmbeddingLabel(kb({ embed_profile: 'fake' }))).toBe('fake');
    // Not indexed and not configured is genuinely unknown — an em dash at the
    // call site, never an invented default.
    expect(kbEmbeddingLabel(kb())).toBeNull();
  });
});

describe('kbSyncAgeMs / kbIsStale', () => {
  const now = Date.parse('2026-08-03T00:00:00Z');

  it('has no age for a base that never synced', () => {
    expect(kbSyncAgeMs(kb(), now)).toBeNull();
  });

  it('survives a timestamp it cannot parse', () => {
    expect(kbSyncAgeMs(kb({ last_synced_at: 'not a date' }), now)).toBeNull();
  });

  it('never calls an upload-only base stale', () => {
    // Nothing re-reads an upload, so "never synced" is its permanent and
    // correct state. Flagging it would train people to ignore the tab.
    expect(kbIsStale(kb({ sync_frequency: 'manual' }), now)).toBe(false);
  });

  it('calls a scheduled base overdue after a month, or if it never ran', () => {
    expect(kbIsStale(kb({ sync_frequency: 'daily' }), now)).toBe(true);
    expect(
      kbIsStale(kb({ sync_frequency: 'daily', last_synced_at: '2026-08-02T00:00:00Z' }), now),
    ).toBe(false);
    expect(
      kbIsStale(kb({ sync_frequency: 'daily', last_synced_at: '2026-06-01T00:00:00Z' }), now),
    ).toBe(true);
  });
});

describe('kbMatchesSearch', () => {
  it('covers name and description, case-folded', () => {
    expect(kbMatchesSearch(kb(), 'HAND')).toBe(true);
    expect(kbMatchesSearch(kb(), 'hr docs')).toBe(true);
    expect(kbMatchesSearch(kb(), 'nothing')).toBe(false);
  });

  it('matches everything on an empty needle', () => {
    expect(kbMatchesSearch(kb(), '')).toBe(true);
    expect(kbMatchesSearch(kb(), '   ')).toBe(true);
  });

  it('survives a base with no description', () => {
    expect(kbMatchesSearch(kb({ description: '' }), 'hand')).toBe(true);
  });
});

describe('drafts', () => {
  it('opens a draft in its wizard and anything else on its page', () => {
    expect(kbHref({ id: 'k1', status: 'draft' })).toBe('/knowledge/new?draft=k1');
    expect(kbHref({ id: 'k1', status: 'active' })).toBe('/knowledge/k1');
  });

  it('says how far a draft got, within the five steps', () => {
    expect(kbDraftSummary({ draft: { step: 2 } })).toMatch(/^Setup 2 of 5 steps done/);
    expect(kbDraftSummary({ draft: {} })).toMatch(/^Setup 1 of 5/);
    expect(kbDraftSummary({ draft: { step: 9 } })).toMatch(/^Setup 5 of 5/);
  });
});
