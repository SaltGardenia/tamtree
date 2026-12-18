/**
 * Settings history — one step's saved settings, ready to restore (planning).
 * Opened from the step panel footer.
 *
 * Lists the draft checkpoints in which this step changed (the server's
 * per-revision summary says which steps each one touched), so every distinct
 * state the step has been saved in appears once. Selecting one shows the
 * settings that differ from the step on screen; **Restore these settings**
 * puts back that step alone — the rest of the workflow is left as it is. A
 * step deleted since comes back from Draft history the same way.
 */

import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { useMemo, useState } from 'react';
import { createPortal } from 'react-dom';

import { Button, Modal, Skeleton, Timestamp } from '../../components/ui';
import { getDraftRevision, listDraftRevisions } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import { equalValue } from './diff';
import { SOURCE_LABEL, revisionTouchesStep } from './draft-summary';
import type { NodeInstance } from '../types';

export interface StepSettingsHistoryProps {
  flowId: string;
  nodeId: string;
  /** The step as it is on the canvas now; null if it is not there. */
  current: NodeInstance | null;
  onRestore: (revisionId: string, nodeId: string) => Promise<void>;
  onClose: () => void;
}

/** One line per setting that differs: its key, then, then now. */
export interface SettingChange {
  key: string;
  then: unknown;
  now: unknown;
}

/** The settings of one step that differ between a saved copy and now:
 *  params by key, plus the step-level settings, credentials and note. */
export function stepChanges(then: NodeInstance, now: NodeInstance | null): SettingChange[] {
  const changes: SettingChange[] = [];
  const thenParams = then.params ?? {};
  const nowParams = now?.params ?? {};
  for (const key of [...new Set([...Object.keys(thenParams), ...Object.keys(nowParams)])].sort()) {
    if (!equalValue(thenParams[key], nowParams[key])) {
      changes.push({ key, then: thenParams[key], now: nowParams[key] });
    }
  }
  if (!equalValue(then.settings, now?.settings)) {
    changes.push({ key: 'Step settings', then: then.settings, now: now?.settings });
  }
  if (!equalValue(then.credentials ?? {}, now?.credentials ?? {})) {
    changes.push({ key: 'Credentials', then: then.credentials, now: now?.credentials });
  }
  if ((then.note ?? '') !== (now?.note ?? '')) {
    changes.push({ key: 'Note', then: then.note, now: now?.note });
  }
  return changes;
}

function show(value: unknown): string {
  if (value === undefined || value === null || value === '') return '(empty)';
  const text = typeof value === 'string' ? value : JSON.stringify(value);
  return text.length > 140 ? `${text.slice(0, 140)}…` : text;
}

function RevisionStep({
  flowId,
  revisionId,
  nodeId,
  current,
  restoring,
  onRestore,
}: {
  flowId: string;
  revisionId: string;
  nodeId: string;
  current: NodeInstance | null;
  restoring: boolean;
  onRestore: () => void;
}) {
  const detail = useQuery({
    queryKey: ['draft-revision', flowId, revisionId],
    queryFn: () => getDraftRevision(flowId, revisionId),
  });
  const then = detail.data?.definition.nodes.find((node) => node.id === nodeId) ?? null;
  const changes = useMemo(() => (then ? stepChanges(then, current) : []), [then, current]);

  if (detail.isLoading) {
    return (
      <div className="space-y-2" aria-busy="true">
        <Skeleton className="h-4 w-3/4" />
        <Skeleton className="h-4 w-1/2" />
      </div>
    );
  }
  if (!detail.data) return <p className="text-sm text-danger-ink">Couldn’t load this draft.</p>;
  if (!then) return <p className="text-sm text-ink-3">This step wasn’t in the workflow yet.</p>;
  return (
    <>
      {changes.length === 0 ? (
        <p className="text-sm text-ink-3">Same as the step on screen — nothing to restore.</p>
      ) : (
        <ul className="space-y-2 text-sm">
          {changes.map((change) => (
            <li key={change.key}>
              <p className="font-semibold text-ink">{change.key}</p>
              <p className="break-words text-good-ink">then: {show(change.then)}</p>
              <p className="break-words text-ink-3">now: {show(change.now)}</p>
            </li>
          ))}
        </ul>
      )}
      <div className="mt-4 flex justify-end">
        <Button
          variant="secondary"
          size="sm"
          onClick={onRestore}
          disabled={restoring || changes.length === 0}
        >
          {restoring ? 'Restoring…' : current ? 'Restore these settings' : 'Restore this step'}
        </Button>
      </div>
    </>
  );
}

export function StepSettingsHistory({
  flowId,
  nodeId,
  current,
  onRestore,
  onClose,
}: StepSettingsHistoryProps) {
  const pages = useInfiniteQuery({
    queryKey: ['draft-revisions', flowId],
    queryFn: ({ pageParam }) => listDraftRevisions(flowId, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const revisions = useMemo(
    () =>
      (pages.data?.pages.flatMap((p) => p.items) ?? []).filter((r) => revisionTouchesStep(r, nodeId)),
    [pages.data, nodeId],
  );
  const [selected, setSelected] = useState<string | null>(null);
  const [restoring, setRestoring] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The newest is usually the step as it is now; the one before is "back".
  const selectedId = selected ?? revisions[1]?.id ?? revisions[0]?.id ?? null;

  const restore = async () => {
    if (!selectedId) return;
    setRestoring(true);
    setError(null);
    try {
      await onRestore(selectedId, nodeId);
      onClose();
    } catch {
      setError('Couldn’t restore these settings — try again.');
      setRestoring(false);
    }
  };

  /* Portalled: it opens from the step panel, inside the canvas, whose stacking
     context would otherwise put the inspector over the dialog. */
  return createPortal(
    <Modal
      isOpen
      onClose={onClose}
      title={`Settings history · ${nodeId}`}
      description="Each saved version of this step’s settings. Restoring puts back this step only — the rest of the workflow stays as it is, and ⌘Z takes it back."
      maxWidth={640}
      bodyClassName="p-0"
    >
      <div className="grid max-h-[70vh] grid-cols-[0.4fr_0.6fr] border-t border-line">
        <div className="max-h-[70vh] overflow-y-auto border-r border-line">
          {pages.isLoading && (
          <div className="space-y-3 px-4 py-4" aria-busy="true">
            <Skeleton className="h-10" />
            <Skeleton className="h-10" />
            <Skeleton className="h-10" />
          </div>
        )}
          {!pages.isLoading && revisions.length === 0 && (
            <p className="px-4 py-6 text-sm text-ink-3">No saved settings for this step yet.</p>
          )}
          {revisions.map((revision) => (
            <button
              key={revision.id}
              type="button"
              onClick={() => {
                setSelected(revision.id);
                setError(null);
              }}
              className={cn(
                'block w-full border-b border-line px-4 py-2.5 text-left hover:bg-surface-2',
                revision.id === selectedId && 'bg-surface-2',
              )}
            >
              <span className="block text-sm font-semibold text-ink">
                <Timestamp iso={revision.updated_at} />
              </span>
              <span className="block text-xs text-ink-3">
                {SOURCE_LABEL[revision.source]}
                {revision.author_name && ` · ${revision.author_name}`}
              </span>
            </button>
          ))}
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
          {selectedId ? (
            <RevisionStep
              flowId={flowId}
              revisionId={selectedId}
              nodeId={nodeId}
              current={current}
              restoring={restoring}
              onRestore={() => void restore()}
            />
          ) : (
            <p className="text-sm text-ink-3">Select a saved version to compare it with now.</p>
          )}
        </div>
      </div>
    </Modal>,
    document.body,
  );
}
