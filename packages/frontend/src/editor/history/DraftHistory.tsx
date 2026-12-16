/**
 * Draft history — the second tab of the version history dialog (planning).
 *
 * The editor autosaves, so an accidental clear is saved before anyone notices.
 * The server keeps every state the draft was saved in as a checkpoint (one per
 * stretch of editing, and always one just before something was removed); this
 * lists them newest first, grouped by day, with "Published as v7" markers
 * between them where a publish happened. Selecting one shows what restoring it
 * would change against the draft on screen.
 *
 * **Restoring is an edit.** The caller writes it through the server (which
 * records its own `restore` checkpoint, so the draft it replaces stays in this
 * list) and hands the result to the canvas as one ⌘Z entry.
 */

import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { History } from 'lucide-react';
import { useMemo, useState } from 'react';

import { Button, Skeleton, Timestamp } from '../../components/ui';
import {
  getDraftRevision,
  listDraftRevisions,
  type DraftPublishMarker,
  type DraftRevision,
} from '../../lib/api/flows';
import { daysAgo, formatWeekdayDate } from '../../lib/ui/format';
import { cn } from '../../lib/ui/utils';
import { diffDefinitions, isEmptyDiff } from './diff';
import { DiffList } from './DiffList';
import { SOURCE_LABEL, draftSummaryLine } from './draft-summary';
import type { FlowDefinition } from '../types';

export interface DraftHistoryProps {
  flowId: string;
  /** The draft on screen — what a restore would replace. */
  currentDraft: FlowDefinition | null;
  /** A code-managed flow: a restore is a hand edit the next push overwrites. */
  managedByCode?: boolean;
  /** Write the restore; resolves once the canvas has the restored draft. */
  onRestore: (revisionId: string) => Promise<void>;
}

type Entry =
  | { kind: 'revision'; at: string; revision: DraftRevision }
  | { kind: 'published'; at: string; marker: DraftPublishMarker };

/** "Today", "Yesterday", or the date — the list's day headings. */
export function dayLabel(iso: string, now = new Date()): string {
  const days = daysAgo(iso, now);
  if (days === 0) return 'Today';
  if (days === 1) return 'Yesterday';
  return formatWeekdayDate(iso);
}

/** Revisions and publish markers in one newest-first list. A revision is
 *  placed by when it was last written (an editor checkpoint grows). */
export function mergeEntries(
  revisions: readonly DraftRevision[],
  markers: readonly DraftPublishMarker[],
): Entry[] {
  const entries: Entry[] = [
    ...revisions.map((revision): Entry => ({ kind: 'revision', at: revision.updated_at, revision })),
    ...markers.map((marker): Entry => ({ kind: 'published', at: marker.published_at, marker })),
  ];
  return entries.sort((a, b) => b.at.localeCompare(a.at));
}

function RevisionDiff({
  flowId,
  revisionId,
  currentDraft,
}: {
  flowId: string;
  revisionId: string;
  currentDraft: FlowDefinition | null;
}) {
  const detail = useQuery({
    queryKey: ['draft-revision', flowId, revisionId],
    queryFn: () => getDraftRevision(flowId, revisionId),
  });
  const diff = useMemo(
    () => (detail.data && currentDraft ? diffDefinitions(currentDraft, detail.data.definition) : null),
    [detail.data, currentDraft],
  );
  if (detail.isLoading) {
    return (
      <div className="space-y-2" aria-busy="true">
        <Skeleton className="h-4 w-3/4" />
        <Skeleton className="h-4 w-1/2" />
      </div>
    );
  }
  if (!diff) return <p className="text-sm text-danger-ink">Couldn’t load this draft.</p>;
  if (isEmptyDiff(diff)) {
    return <p className="text-sm text-ink-3">Same as the draft on screen — nothing to restore.</p>;
  }
  return <DiffList diff={diff} />;
}

export function DraftHistory({ flowId, currentDraft, managedByCode, onRestore }: DraftHistoryProps) {
  const pages = useInfiniteQuery({
    queryKey: ['draft-revisions', flowId],
    queryFn: ({ pageParam }) => listDraftRevisions(flowId, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const revisions = useMemo(() => pages.data?.pages.flatMap((p) => p.items) ?? [], [pages.data]);
  const markers = useMemo(() => pages.data?.pages.flatMap((p) => p.published) ?? [], [pages.data]);
  const entries = useMemo(() => mergeEntries(revisions, markers), [revisions, markers]);

  const [selected, setSelected] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [error, setError] = useState<string | null>(null);
  /* Default: the newest checkpoint *before* the current one — the newest is
     usually the draft on screen, and the one before it is what "take it back"
     means. */
  const selectedId = selected ?? revisions[1]?.id ?? revisions[0]?.id ?? null;
  const selectedRevision = revisions.find((r) => r.id === selectedId) ?? null;

  const restore = async () => {
    if (!selectedId) return;
    setRestoring(true);
    setError(null);
    try {
      await onRestore(selectedId);
    } catch {
      setError('Couldn’t restore this draft — try again.');
      setRestoring(false);
    }
  };

  let lastDay = '';
  return (
    <div className="grid max-h-[70vh] grid-cols-[0.42fr_0.58fr] border-t border-line">
      <div className="max-h-[70vh] overflow-y-auto border-r border-line" data-testid="draft-history-list">
        {pages.isLoading && (
          <div className="space-y-3 px-4 py-4" aria-busy="true">
            <Skeleton className="h-10" />
            <Skeleton className="h-10" />
            <Skeleton className="h-10" />
          </div>
        )}
        {!pages.isLoading && revisions.length === 0 && (
          <p className="px-4 py-6 text-sm text-ink-3">
            No saved drafts yet. Every save from now on is kept here for 90 days.
          </p>
        )}
        {entries.map((entry) => {
          const day = dayLabel(entry.at);
          const heading = day !== lastDay;
          lastDay = day;
          return (
            <div key={entry.kind === 'revision' ? entry.revision.id : `v${entry.marker.version}`}>
              {heading && (
                <p className="bg-surface-2 px-4 py-1 text-xs font-semibold uppercase tracking-wide text-ink-3">
                  {day}
                </p>
              )}
              {entry.kind === 'published' ? (
                <p className="flex items-center gap-2 border-b border-line px-4 py-1.5 text-xs font-medium text-brand-ink">
                  <span className="h-px grow bg-brand-soft" aria-hidden />
                  Published as v{entry.marker.version}
                  <span className="h-px grow bg-brand-soft" aria-hidden />
                </p>
              ) : (
                <button
                  type="button"
                  onClick={() => {
                    setSelected(entry.revision.id);
                    setConfirming(false);
                    setError(null);
                  }}
                  className={cn(
                    'block w-full border-b border-line px-4 py-2.5 text-left hover:bg-surface-2',
                    entry.revision.id === selectedId && 'bg-surface-2',
                  )}
                >
                  <span className="flex items-center gap-2">
                    <span className="text-sm font-semibold text-ink">
                      <Timestamp iso={entry.revision.updated_at} />
                    </span>
                    {entry.revision.source !== 'editor' && (
                      <span className="rounded-full bg-surface-2 px-2 py-0.5 text-xs font-semibold text-ink-2">
                        {SOURCE_LABEL[entry.revision.source]}
                      </span>
                    )}
                  </span>
                  <span className="mt-0.5 block truncate text-sm text-ink-2">
                    {draftSummaryLine(entry.revision.source, entry.revision.summary)}
                  </span>
                  {entry.revision.author_name && (
                    <span className="block text-xs text-ink-3">by {entry.revision.author_name}</span>
                  )}
                </button>
              )}
            </div>
          );
        })}
        {pages.hasNextPage && (
          <div className="px-4 py-3">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => void pages.fetchNextPage()}
              disabled={pages.isFetchingNextPage}
            >
              {pages.isFetchingNextPage ? 'Loading…' : 'Show older'}
            </Button>
          </div>
        )}
      </div>

      <div className="max-h-[70vh] overflow-y-auto px-5 py-4">
        {error && (
          <p className="mb-3 rounded border border-danger-soft bg-danger-soft px-3 py-2 text-sm text-danger-ink">
            {error}
          </p>
        )}
        {!selectedRevision ? (
          <p className="text-sm text-ink-3">Select a saved draft to see what restoring it would change.</p>
        ) : (
          <>
            <div className="mb-3 flex items-center gap-2">
              <p className="grow text-sm font-semibold text-ink">
                Restoring <Timestamp iso={selectedRevision.updated_at} /> would change
              </p>
              {!confirming && (
                <Button
                  variant="secondary"
                  size="sm"
                  icon={<History className="h-4 w-4" aria-hidden />}
                  onClick={() => setConfirming(true)}
                >
                  Restore
                </Button>
              )}
            </div>
            {confirming && (
              <div className="mb-3 rounded border border-line bg-surface-2 px-3 py-2">
                <p className="text-sm text-ink-2">
                  Restore this draft? Your current draft stays in history, and ⌘Z takes the restore
                  back.
                  {managedByCode &&
                    ' This workflow is managed by code — the next push will overwrite the restore.'}
                </p>
                <div className="mt-2 flex justify-end gap-2">
                  <Button variant="ghost" size="sm" onClick={() => setConfirming(false)} disabled={restoring}>
                    Cancel
                  </Button>
                  <Button variant="secondary" size="sm" onClick={() => void restore()} disabled={restoring}>
                    {restoring ? 'Restoring…' : 'Restore draft'}
                  </Button>
                </div>
              </div>
            )}
            <RevisionDiff flowId={flowId} revisionId={selectedRevision.id} currentDraft={currentDraft} />
          </>
        )}
      </div>
    </div>
  );
}
