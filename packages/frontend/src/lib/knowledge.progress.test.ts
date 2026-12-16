import { describe, expect, it } from 'vitest';

import {
  DOCUMENT_POLL_MS,
  documentsRefetchInterval,
  hasActiveDocument,
  ingestActivityLabel,
  ingestStageLabel,
  type KbDocument,
} from './api/knowledge';

const doc = (overrides: Partial<KbDocument>): KbDocument =>
  ({
    id: 'd1',
    kb_id: 'kb1',
    source_kind: 'url',
    uri: 'https://example.test/a',
    title: '',
    tags: [],
    mime_type: 'text/html',
    status: 'ready',
    ingest_stage: '',
    error: '',
    warning: '',
    parent_document_id: null,
    chunk_count: 3,
    source_version: null,
    run_id: null,
    created_at: '2026-08-02T10:00:00',
    updated_at: '2026-08-02T10:00:00',
    ...overrides,
  }) as KbDocument;

describe('documentsRefetchInterval', () => {
  it('polls while work is in flight and stops once it settles', () => {
    // An always-on interval would keep a settled KB talking to the server
    // forever for a list that cannot change on its own.
    expect(documentsRefetchInterval([doc({ status: 'ingesting' })])).toBe(DOCUMENT_POLL_MS);
    expect(documentsRefetchInterval([doc({ status: 'pending' })])).toBe(DOCUMENT_POLL_MS);
    expect(documentsRefetchInterval([doc({ status: 'ready' })])).toBe(false);
    expect(documentsRefetchInterval([doc({ status: 'error' })])).toBe(false);
  });

  it('treats a failed document as settled, not as work in progress', () => {
    // It is finished — badly, but finished. Polling on would never stop.
    expect(hasActiveDocument([doc({ status: 'error' })])).toBe(false);
  });

  it('handles the list not being loaded yet', () => {
    expect(documentsRefetchInterval(undefined)).toBe(false);
    expect(documentsRefetchInterval([])).toBe(false);
  });
});

describe('ingestStageLabel', () => {
  it('names the stage in terms of the document, not the pipeline', () => {
    expect(ingestStageLabel(doc({ status: 'ingesting', ingest_stage: 'fetching' }))).toBe(
      'Reading…',
    );
    expect(ingestStageLabel(doc({ status: 'ingesting', ingest_stage: 'indexing' }))).toBe(
      'Saving…',
    );
    // The crawl's own stage: it is enumerating pages, and calling that
    // "Reading…" would suggest it had started on the content.
    expect(ingestStageLabel(doc({ status: 'ingesting', ingest_stage: 'discovering' }))).toBe(
      'Finding pages…',
    );
  });

  it('shows nothing for a document that is not running', () => {
    // The stage is best-effort and is not cleared until a terminal status, so
    // trusting it alone would leave "Indexing…" on a document that finished
    // minutes ago. `status` is the truth; the stage only refines it.
    expect(ingestStageLabel(doc({ status: 'ready', ingest_stage: 'embedding' }))).toBe('');
  });

  it('falls back to nothing for a stage it has no copy for', () => {
    // A source may report anything through `report_stage`. An unknown value
    // must degrade to the plain status, never render a raw pipeline token.
    expect(ingestStageLabel(doc({ status: 'ingesting', ingest_stage: 'reticulating' }))).toBe('');
    expect(ingestStageLabel(doc({ status: 'ingesting', ingest_stage: '' }))).toBe('');
  });
});

describe('ingestActivityLabel', () => {
  it('counts what is still running against the whole list', () => {
    const docs = [
      doc({ id: 'a', status: 'ingesting' }),
      doc({ id: 'b', status: 'pending' }),
      doc({ id: 'c', status: 'ready' }),
    ];
    expect(ingestActivityLabel(docs)).toBe('2 of 3 documents processing');
  });

  it('says nothing at all when nothing is running', () => {
    expect(ingestActivityLabel([doc({ status: 'ready' })])).toBe('');
    expect(ingestActivityLabel(undefined)).toBe('');
  });

  it('agrees with itself on a single document', () => {
    expect(ingestActivityLabel([doc({ status: 'ingesting' })])).toBe('1 of 1 document processing');
  });
});
