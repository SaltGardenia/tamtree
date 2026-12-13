import { describe, expect, it } from 'vitest';

import { kbOptionLabel, kbReadiness } from './knowledge';

const base = {
  id: 'kb-1',
  name: 'Handbook',
  status: 'active' as const,
  backing: 'vector_store' as const,
  document_count: 4,
  active_document_count: 0,
  error_document_count: 0,
  chunk_count: 40,
};

describe('kbReadiness (knowledge indexing 5.3)', () => {
  it('names each state, and whether it can be chosen at all', () => {
    expect(kbReadiness({ ...base, status: 'draft' })).toMatchObject({
      state: 'draft',
      usable: false,
    });
    expect(kbReadiness({ ...base, backing: null })).toMatchObject({
      state: 'unbound',
      usable: false,
      fix: { href: '/knowledge/kb-1?tab=settings' },
    });
    expect(kbReadiness({ ...base, document_count: 0, chunk_count: 0 })).toMatchObject({
      state: 'empty',
      usable: true,
    });
    expect(
      kbReadiness({ ...base, active_document_count: 3, chunk_count: 0 }),
    ).toMatchObject({ state: 'indexing', label: 'Indexing 3 documents' });
    expect(kbReadiness({ ...base, error_document_count: 2 })).toMatchObject({
      state: 'failed',
      label: '2 failed',
    });
    expect(kbReadiness(base, 'open')).toMatchObject({
      state: 'store_unhealthy',
      tone: 'danger',
      fix: { href: '/settings/vector-stores' },
    });
    expect(kbReadiness(base)).toMatchObject({ state: 'ready', usable: true, fix: null });
  });

  it('labels a picker row with where a base stands, unless it is ready', () => {
    expect(kbOptionLabel(base)).toBe('Handbook');
    expect(kbOptionLabel({ ...base, document_count: 0, chunk_count: 0 })).toBe(
      'Handbook — no documents yet',
    );
  });
});

describe('kbReadiness for an attached base (ADR D3)', () => {
  it('is ready with no documents of its own, and says what it reads', () => {
    const readiness = kbReadiness({
      id: 'kb-1',
      status: 'active',
      backing: 'vector_store',
      mode: 'attached',
      attached: {
        collection: 'handbook',
        vector: '',
        text_field: 'body',
        id_field: '',
        title_field: '',
        uri_field: '',
        metadata_fields: [],
      },
      document_count: 0,
      chunk_count: 0,
    });
    expect(readiness).toMatchObject({ state: 'ready', usable: true, label: 'Reads handbook' });
  });
});
