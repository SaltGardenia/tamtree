import { describe, expect, it } from 'vitest';

import {
  childProgressLabel,
  defaultPasteFilename,
  pasteMimeType,
  documentCounts,
  documentProgressLabel,
  isStuck,
  documentUploadRules,
  lastSyncedLabel,
  matchReuploads,
  queuedForLabel,
  syncFrequencyLabel,
} from './knowledge';

const NOW = new Date('2026-08-02T12:00:00Z');

describe('lastSyncedLabel', () => {
  it('reads a KB that has never been swept as “Never synced”', () => {
    // `null` is what the column holds until the first tick stamps it, and it is
    // the same state a KB left on “Manually” stays in forever.
    expect(lastSyncedLabel(null, NOW)).toBe('Never synced');
  });

  it('degrades to “Never synced” on an unparseable timestamp', () => {
    // Rather than rendering “Last synced NaNm ago” in the one place a user
    // looks to check the feature is working at all.
    expect(lastSyncedLabel('not a date', NOW)).toBe('Never synced');
  });

  it('coarsens the age to the grain the schedule actually has', () => {
    // The sweep ticks every 30 minutes, so anything finer than minutes would
    // claim a precision the schedule cannot deliver.
    expect(lastSyncedLabel('2026-08-02T11:59:30Z', NOW)).toBe('Last synced just now');
    expect(lastSyncedLabel('2026-08-02T11:15:00Z', NOW)).toBe('Last synced 45m ago');
    expect(lastSyncedLabel('2026-08-02T09:00:00Z', NOW)).toBe('Last synced 3h ago');
    expect(lastSyncedLabel('2026-07-30T12:00:00Z', NOW)).toBe('Last synced 3d ago');
  });

  it('never reports a negative age from a clock skewed ahead', () => {
    expect(lastSyncedLabel('2026-08-02T12:05:00Z', NOW)).toBe('Last synced just now');
  });
});

describe('syncFrequencyLabel', () => {
  it('names each cadence in plain language', () => {
    expect(syncFrequencyLabel('manual')).toBe('Manually');
    expect(syncFrequencyLabel('6h')).toBe('Every 6 hours');
    expect(syncFrequencyLabel('weekly')).toBe('Weekly');
  });

  it('falls back to the raw value for a cadence it does not know', () => {
    // A server that grows a cadence before the client does should render the
    // value, not a blank.
    expect(syncFrequencyLabel('fortnightly')).toBe('fortnightly');
  });
});

describe('queuedForLabel (knowledge indexing 1.4)', () => {
  const now = Date.parse('2026-12-06T10:00:00Z');
  const queued = (updated_at: string) => ({ status: 'pending', updated_at });

  it('says nothing for the first minute', () => {
    expect(queuedForLabel(queued('2026-12-06T09:59:30Z'), now)).toBe('');
  });

  it('counts minutes, then hours', () => {
    expect(queuedForLabel(queued('2026-12-06T09:56:00Z'), now)).toBe('Queued for 4 min');
    expect(queuedForLabel(queued('2026-12-06T07:30:00Z'), now)).toBe('Queued for 2 h');
  });

  it('reads a naive server timestamp as UTC', () => {
    expect(queuedForLabel(queued('2026-12-06T09:50:00'), now)).toBe('Queued for 10 min');
    expect(queuedForLabel(queued('2026-12-06T09:50:00+00:00'), now)).toBe('Queued for 10 min');
  });

  it('is only about queued documents', () => {
    expect(queuedForLabel({ status: 'ingesting', updated_at: '2026-12-06T09:00:00Z' }, now)).toBe('');
  });
});

describe('childProgressLabel (knowledge indexing 1.3)', () => {
  const crawl = { id: 'crawl', source_kind: 'crawl' };
  const page = (status: string) => ({ parent_document_id: 'crawl', status });

  it('counts the pages indexed while some are still going', () => {
    expect(childProgressLabel(crawl, [page('ready'), page('pending'), page('ingesting')])).toBe(
      '1 of 3 pages indexed',
    );
  });

  it('goes quiet once every page has settled, failures included', () => {
    expect(childProgressLabel(crawl, [page('ready'), page('error')])).toBe('');
  });

  it('says nothing for a document that found nothing', () => {
    expect(childProgressLabel(crawl, [{ parent_document_id: null, status: 'pending' }])).toBe('');
  });

  it('calls a folder\'s finds documents, not pages', () => {
    expect(
      childProgressLabel({ id: 'crawl', source_kind: 'local_volume' }, [page('pending')]),
    ).toBe('0 of 1 documents indexed');
  });
});

describe('matchReuploads (knowledge indexing 1.5)', () => {
  const waiting = (id: string, uri: string, title = '') => ({
    id,
    status: 'needs_reupload',
    uri,
    title,
  });

  it('pairs each file with the document waiting for it, by name', () => {
    const { matched, unmatched } = matchReuploads(
      [{ name: 'b.pdf' }, { name: 'a.pdf' }, { name: 'stray.pdf' }],
      [waiting('1', 'a.pdf'), waiting('2', 'b.pdf'), { ...waiting('3', 'stray.pdf'), status: 'ready' }],
    );
    expect(matched.map((m) => [m.file.name, m.documentId])).toEqual([
      ['b.pdf', '2'],
      ['a.pdf', '1'],
    ]);
    expect(unmatched.map((f) => f.name)).toEqual(['stray.pdf']);
  });

  it('gives each document one file, even when two share a name', () => {
    const { matched, unmatched } = matchReuploads(
      [{ name: 'a.pdf' }, { name: 'a.pdf' }, { name: 'a.pdf' }],
      [waiting('1', 'a.pdf'), waiting('2', 'folder/a.pdf')],
    );
    expect(matched.map((m) => m.documentId)).toEqual(['1', '2']);
    expect(unmatched).toHaveLength(1);
  });

  it('also matches on the title', () => {
    const { matched } = matchReuploads([{ name: 'Policy.docx' }], [waiting('1', 'x', 'Policy.docx')]);
    expect(matched[0].documentId).toBe('1');
  });
});

describe('documentUploadRules (knowledge indexing 1.6)', () => {
  it('falls back to the built-in list, Word included, until the server answers', () => {
    const rules = documentUploadRules();
    expect(rules.accept).toContain('.docx');
    expect(rules.maxBytes).toBe(25 * 1024 * 1024);
  });

  it('is built from what the server serves', () => {
    const rules = documentUploadRules({
      types: [
        { label: 'PDF', mime: 'application/pdf', extensions: ['.pdf'] },
        { label: 'Word', mime: 'x', extensions: ['.docx'] },
        { label: 'Text', mime: 'text/plain', extensions: ['.txt'] },
      ],
      max_bytes: 10 * 1024 * 1024,
    });
    expect(rules.accept).toBe('.pdf,.docx,.txt');
    expect(rules.maxBytes).toBe(10 * 1024 * 1024);
    expect(rules.hint).toMatch(/^PDF, Word or Text\. Up to 10 MB each/);
  });
});

describe('indexing visibility helpers (knowledge indexing 4.2)', () => {
  it('buckets documents the way the summary bar names them', () => {
    const counts = documentCounts(
      ['ready', 'ready', 'pending', 'ingesting', 'error', 'needs_reupload'].map((status) => ({
        status,
      })),
    );
    expect(counts).toEqual({ all: 6, ready: 2, processing: 2, failed: 1, needs_file: 1 });
  });

  it('counts passages only while embedding, and only once it knows the total', () => {
    const running = (done: number | null, total: number | null) => ({
      status: 'ingesting',
      progress: { started_at: null, pieces_done: done, pieces_total: total },
    });
    expect(documentProgressLabel(running(1200, 3400))).toBe('1,200 / 3,400 passages');
    expect(documentProgressLabel(running(null, null))).toBe('');
    expect(documentProgressLabel({ ...running(5, 5), status: 'ready' })).toBe('');
  });

  it('calls a quiet ingest stuck after fifteen minutes', () => {
    const now = Date.parse('2026-12-07T10:00:00Z');
    expect(isStuck({ status: 'ingesting', updated_at: '2026-12-07T09:40:00' }, now)).toBe(true);
    expect(isStuck({ status: 'ingesting', updated_at: '2026-12-07T09:50:00' }, now)).toBe(false);
    expect(isStuck({ status: 'pending', updated_at: '2026-12-07T09:00:00' }, now)).toBe(false);
  });
});

describe('defaultPasteFilename (journey review)', () => {
  it('names pasted markdown .md, so it is parsed with its headings and title', () => {
    expect(defaultPasteFilename('# Remote work\n\nUp to three days.')).toBe('pasted.md');
    expect(defaultPasteFilename('Intro\n\n## Remote work\nUp to three days.')).toBe('pasted.md');
  });

  it('leaves plain text, and a # that is not a heading, as .txt', () => {
    expect(defaultPasteFilename('Up to three days a week.')).toBe('pasted.txt');
    expect(defaultPasteFilename('Ticket #42 is open\n#hashtag')).toBe('pasted.txt');
  });
});

describe('pasteMimeType (journey review)', () => {
  it('sends a markdown name as markdown, and anything else as plain text', () => {
    expect(pasteMimeType('pasted.md')).toBe('text/markdown');
    expect(pasteMimeType('Notes.MARKDOWN')).toBe('text/markdown');
    // A records name stays generic, so the server routes it by its name.
    expect(pasteMimeType('products.csv')).toBe('text/plain');
    expect(pasteMimeType('pasted.txt')).toBe('text/plain');
  });
});
