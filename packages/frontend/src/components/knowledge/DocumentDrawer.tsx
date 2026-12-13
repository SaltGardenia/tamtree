/**
 * Knowledge indexing 4.3: what was indexed from one document.
 *
 * Opened from a document's name in the table, or from a search result's "Open
 * in document", which scrolls to that passage. The passages are read back from
 * the vector store on demand and never kept — Tamtree stores no knowledge
 * content (ADR 0032) — so they page in order, one document at a time.
 */

import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { useEffect, useRef } from 'react';

import { ApiError } from '../../lib/api';
import {
  documentLabel,
  documentStatusLabel,
  fieldLabel,
  getDocument,
  listDocumentChunks,
  type DocumentChunk,
} from '../../lib/knowledge';
import { cn } from '../../lib/utils';
import { PassageText } from './PassageText';
import { Button, noticeBox, noticeInk, Skeleton, SlidePanel, Timestamp } from '../ui';

/** Pages fetched at most while looking for a passage a search result named. */
const FIND_PAGES = 20;

function headingPath(metadata: Record<string, unknown>): string {
  const path = metadata.headings_path;
  return Array.isArray(path) ? path.map(String).join(' › ') : '';
}

function Passage({ chunk, focused }: { chunk: DocumentChunk; focused: boolean }) {
  const heading = headingPath(chunk.metadata);
  const page = chunk.metadata.page;
  return (
    <li
      id={`passage-${chunk.id}`}
      className={cn(
        'rounded border p-3',
        focused ? 'border-brand bg-brand-soft' : 'border-line-2 bg-surface',
      )}
      data-focused={focused || undefined}
    >
      <div className="flex flex-wrap gap-x-2 text-xs text-ink-3 tabular-nums">
        <span>#{chunk.ord + 1}</span>
        {heading && <span>{heading}</span>}
        {page !== undefined && page !== null && <span>page {String(page)}</span>}
      </div>
      <p className="mt-1 text-sm whitespace-pre-wrap text-ink-2">
        <PassageText text={chunk.text} />
      </p>
    </li>
  );
}

export function DocumentDrawer({
  kbId,
  documentId,
  focusChunkId,
  onClose,
  onReingest,
}: {
  kbId: string;
  documentId: string | null;
  /** A passage to scroll to: the one a search result opened. */
  focusChunkId?: string | null;
  onClose: () => void;
  onReingest?: (documentId: string) => void;
}) {
  const open = documentId !== null;
  const detail = useQuery({
    queryKey: ['kb-document', kbId, documentId],
    queryFn: () => getDocument(kbId, documentId!),
    enabled: open,
  });
  const chunks = useInfiniteQuery({
    queryKey: ['kb-document-chunks', kbId, documentId],
    queryFn: ({ pageParam }) => listDocumentChunks(kbId, documentId!, pageParam),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_offset ?? undefined,
    enabled: open,
    retry: false,
  });
  const passages = chunks.data?.pages.flatMap((page) => page.items) ?? [];
  const found = focusChunkId ? passages.some((chunk) => chunk.id === focusChunkId) : false;

  // From a search result: page until that passage is here, then show it.
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = chunks;
  const pagesLoaded = chunks.data?.pages.length ?? 0;
  useEffect(() => {
    if (focusChunkId && !found && hasNextPage && !isFetchingNextPage && pagesLoaded < FIND_PAGES) {
      void fetchNextPage();
    }
  }, [focusChunkId, found, hasNextPage, isFetchingNextPage, pagesLoaded, fetchNextPage]);
  const scrolled = useRef<string | null>(null);
  useEffect(() => {
    if (!focusChunkId || !found || scrolled.current === focusChunkId) return;
    scrolled.current = focusChunkId;
    document
      .getElementById(`passage-${focusChunkId}`)
      ?.scrollIntoView?.({ block: 'center', behavior: 'smooth' });
  }, [focusChunkId, found]);

  const doc = detail.data;
  const unavailable =
    chunks.error instanceof ApiError && chunks.error.code === 'chunks_unavailable'
      ? chunks.error.message
      : null;
  const source = Object.entries(doc?.source ?? {}).filter(
    ([, value]) => value !== '' && value !== null && value !== undefined,
  );

  return (
    <SlidePanel
      isOpen={open}
      onClose={onClose}
      width={640}
      title={doc ? documentLabel(doc) : 'Document'}
      subtitle={doc ? documentStatusLabel(doc.status) : undefined}
    >
      {detail.isLoading && <Skeleton className="h-24 w-full" />}
      {doc && (
        <div className="flex flex-col gap-5" data-testid="document-drawer">
          <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
            <dt className="text-ink-3">Added</dt>
            <dd>
              <Timestamp iso={doc.created_at} />
            </dd>
            {doc.progress?.finished_at && (
              <>
                <dt className="text-ink-3">Last indexed</dt>
                <dd>
                  <Timestamp iso={doc.progress.finished_at} />
                </dd>
              </>
            )}
            <dt className="text-ink-3">Passages</dt>
            <dd className="tabular-nums">{doc.chunk_count}</dd>
          </dl>

          {doc.status === 'error' && doc.error && (
            <div className={cn('rounded border p-3', noticeBox('error'))}>
              <p className={cn('text-sm whitespace-pre-wrap', noticeInk('error'))}>{doc.error}</p>
              {onReingest && (
                <Button variant="secondary" className="mt-2" onClick={() => onReingest(doc.id)}>
                  Re-ingest
                </Button>
              )}
            </div>
          )}
          {doc.warning && (
            <p
              className={cn(
                'rounded border p-3 text-sm whitespace-pre-wrap',
                noticeBox('warn'),
                noticeInk('warn'),
              )}
            >
              {doc.warning}
            </p>
          )}

          {source.length > 0 && (
            <section>
              <h3 className="text-sm font-semibold text-ink">Read from</h3>
              <dl className="mt-1 grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
                {source.map(([key, value]) => (
                  <div key={key} className="contents">
                    <dt className="text-ink-3">{fieldLabel(key)}</dt>
                    <dd className="break-all text-ink-2">
                      {typeof value === 'string' ? value : JSON.stringify(value)}
                    </dd>
                  </div>
                ))}
              </dl>
            </section>
          )}
          {doc.metadata_keys.length > 0 && (
            <p className="text-sm text-ink-3">
              Filterable on:{' '}
              <span className="text-ink-2">
                {[...new Set(doc.metadata_keys.map(fieldLabel))].join(', ')}
              </span>
            </p>
          )}

          <section>
            <h3 className="text-sm font-semibold text-ink">What was indexed</h3>
            {unavailable && <p className="mt-1 text-sm text-ink-3">{unavailable}</p>}
            {!unavailable && chunks.isError && (
              <p className="mt-1 text-sm text-danger-ink">Couldn’t read the passages back.</p>
            )}
            {chunks.isSuccess && passages.length === 0 && (
              <p className="mt-1 text-sm text-ink-3">Nothing indexed from this document.</p>
            )}
            <ol className="mt-2 flex flex-col gap-2">
              {passages.map((chunk) => (
                <Passage key={chunk.id} chunk={chunk} focused={chunk.id === focusChunkId} />
              ))}
            </ol>
            {hasNextPage && (
              <Button
                variant="ghost"
                className="mt-2"
                disabled={isFetchingNextPage}
                onClick={() => void fetchNextPage()}
              >
                {isFetchingNextPage ? 'Loading…' : 'Show more passages'}
              </Button>
            )}
          </section>
        </div>
      )}
    </SlidePanel>
  );
}
